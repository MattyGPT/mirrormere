"""Focused unit & integration tests for Adaptive Idle-CPU Scaling and live status reporting."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import SystemHealthOut
from mirrormere.worker.handlers import faces as faces_handler
from mirrormere.worker.supervisor import (
    WorkerSupervisor,
    compute_adaptive_cpu_budget,
    compute_adaptive_lane_caps,
    compute_adaptive_lane_targets,
    compute_face_runtime_tuning,
)


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()
    return db, cfg


def _enqueue_dummy_jobs(
    db: Database,
    *,
    lane: str,
    job_type: str,
    count: int,
    prefix: str,
) -> None:
    with db.write_tx() as wconn:
        for i in range(count):
            jobs_q.enqueue_job(
                wconn,
                lane=lane,
                job_type=job_type,
                dedupe_key=f"{prefix}:{lane}:{i}",
                payload={"synthetic": i},
            )


def _ac_health(*, on_ac: bool = True) -> SystemHealthOut:
    return SystemHealthOut(
        on_ac_power=on_ac,
        battery_pct=100 if on_ac else 52,
        disk_free_gib=150.0,
        ram_used_pct=38.0,
        warnings=[] if on_ac else ["Running on battery power (52%)"],
    )


# ---------------------------------------------------------------------------
# 1. Pure CPU Budget, Caps & Small-Host Safety
# ---------------------------------------------------------------------------


def test_adaptive_cpu_budget_caps_and_small_host_safety() -> None:
    # Reserves >= 25% (min 4 on >4-thread hosts, 2 on <=4-thread hosts)
    assert compute_adaptive_cpu_budget(4) == 2
    assert compute_adaptive_cpu_budget(8) == 4
    assert compute_adaptive_cpu_budget(12) == 8
    assert compute_adaptive_cpu_budget(16) == 12
    assert compute_adaptive_cpu_budget(24) == 18
    assert compute_adaptive_cpu_budget(32) == 24

    caps_24 = compute_adaptive_lane_caps(24)
    assert caps_24["face_cpu"] == 6
    assert caps_24["visual_embed_cpu"] == 6
    assert caps_24["ocr_cpu"] == 4
    assert caps_24["thumbs"] == 8

    caps_16 = compute_adaptive_lane_caps(16)
    assert caps_16["face_cpu"] == 6
    assert caps_16["visual_embed_cpu"] == 4
    assert caps_16["ocr_cpu"] == 4
    assert caps_16["thumbs"] == 6

    # Small 4-thread laptop never oversubscribes
    baselines = {
        "ingest_fast": 5,
        "thumbs": 4,
        "visual_embed_cpu": 2,
        "face_cpu": 2,
        "ocr_cpu": 2,
        "audio_cpu": 1,
    }
    states = {k: "running" for k in baselines}
    targets_4 = compute_adaptive_lane_targets(
        lanes=tuple(baselines.keys()),
        baseline_concurrencies=baselines,
        lane_states=states,
        lane_activity={"face_cpu": (50, 2)},
        on_ac_power=True,
        performance_profile="auto",
        cpu_count=4,
    )
    assert targets_4["face_cpu"] == 2  # Zero boost on 4-thread host

    # Boosted face runtime tuning stays within budget and uses 2-session pool at >= 4 slots
    assert compute_face_runtime_tuning(
        effective_face_slots=2,
        baseline_face_slots=2,
        configured_face_threads=4,
        cpu_count=24,
    ) == (None, 1)
    assert compute_face_runtime_tuning(
        effective_face_slots=6,
        baseline_face_slots=2,
        configured_face_threads=4,
        cpu_count=24,
    ) == (3, 2)
    assert compute_face_runtime_tuning(
        effective_face_slots=6,
        baseline_face_slots=2,
        configured_face_threads=4,
        cpu_count=16,
    ) == (2, 2)
    # Respects lower user-configured face_cpu_threads
    assert compute_face_runtime_tuning(
        effective_face_slots=6,
        baseline_face_slots=2,
        configured_face_threads=2,
        cpu_count=24,
    ) == (2, 2)


# ---------------------------------------------------------------------------
# 2. Busy Other CPU Lanes -> Stays at Baseline (2)
# ---------------------------------------------------------------------------


def test_face_lane_stays_at_baseline_when_other_cpu_lanes_are_busy(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        _enqueue_dummy_jobs(db, lane="face_cpu", job_type="face_detect", count=40, prefix="busy")
        _enqueue_dummy_jobs(
            db, lane="visual_embed_cpu", job_type="visual_embed", count=20, prefix="busy"
        )
        _enqueue_dummy_jobs(db, lane="thumbs", job_type="thumb_gen", count=20, prefix="busy")

        now_box = [100.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=5.0,
            adaptive_scale_down_hold_s=8.0,
            adaptive_cooldown_s=6.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        # Even after hysteresis delay elapses, busy peers keep face_cpu at baseline 2
        sup.reconcile_adaptive_scaling_once(now=100.0)
        now_box[0] = 110.0
        eff = sup.reconcile_adaptive_scaling_once(now=110.0)
        assert eff["face_cpu"] == 2
        assert eff["visual_embed_cpu"] == 2
        assert eff["thumbs"] == 4
        assert sup.effective_lane_concurrency("face_cpu") == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Idle Peers + AC Power -> Boosts face_cpu & Scales Back Down on Peer Wakeup
# ---------------------------------------------------------------------------


def test_idle_peers_ac_boost_hysteresis_and_peer_wakeup_scaledown(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        # Only face_cpu has active work; paused vlm_local must NOT block CPU idle boost!
        _enqueue_dummy_jobs(db, lane="face_cpu", job_type="face_detect", count=50, prefix="boost")
        _enqueue_dummy_jobs(db, lane="vlm_local", job_type="vlm_tag", count=10, prefix="gpu")
        with db.write_tx() as wconn:
            jobs_q.pause_lane(wconn, "vlm_local")

        now_box = [100.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            lanes=("thumbs", "visual_embed_cpu", "face_cpu", "ocr_cpu", "vlm_local"),
            poll_interval_s=0.5,
            settings_poll_s=60.0,
            reaper_interval_s=60.0,
            heartbeat_interval_s=60.0,
            health_poll_s=60.0,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=5.0,
            adaptive_scale_down_hold_s=8.0,
            adaptive_cooldown_s=6.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        # Pause processing by keeping worker loop idle? No, test threads directly without
        # executing jobs by pausing claim or verifying on an unstarted/started supervisor.
        # Here we pause vlm_local and check full thread scaling on a started supervisor with
        # run_after in the past vs fake queue activity:
        # Pause face_cpu? No, paused lanes don't boost; instead keep jobs queued without starting
        # handlers, OR inspect thread counts by starting supervisor on lanes with delayed poll.
        # Let's test both reconcile state AND live thread pool scaling cleanly!
        eff_t0 = sup.reconcile_adaptive_scaling_once(now=100.0)
        assert eff_t0["face_cpu"] == 2  # Waiting for scale-up hysteresis (5s)

        eff_t3 = sup.reconcile_adaptive_scaling_once(now=103.0)
        assert eff_t3["face_cpu"] == 2  # Still inside 5s delay

        eff_t5 = sup.reconcile_adaptive_scaling_once(now=105.0)
        assert eff_t5["face_cpu"] == 6  # Boosted to 6 on 24-thread host!
        assert sup.effective_lane_concurrency("face_cpu") == 6

        # Baseline in pipeline_lanes MUST remain untouched at 2!
        with db.read_conn() as rconn:
            row = rconn.execute(
                "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'face_cpu'"
            ).fetchone()
            assert int(row["concurrency_limit"]) == 2

        # Another CPU lane wakes up (visual_embed_cpu gets queued jobs) -> immediate scale-down!
        _enqueue_dummy_jobs(
            db, lane="visual_embed_cpu", job_type="visual_embed", count=15, prefix="wake"
        )
        eff_wake = sup.reconcile_adaptive_scaling_once(now=106.0)
        assert eff_wake["face_cpu"] == 2
        assert sup.effective_lane_concurrency("face_cpu") == 2

        # Clear visual_embed_cpu jobs -> cooldown prevents immediate flapping back up
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM jobs WHERE lane = 'visual_embed_cpu'")

        eff_cd = sup.reconcile_adaptive_scaling_once(now=108.0)
        assert eff_cd["face_cpu"] == 2  # Inside 6s post-contention cooldown (106 + 6 = 112)

        # Past cooldown (112) -> starts 5s scale-up stability window -> boosts at 117
        assert sup.reconcile_adaptive_scaling_once(now=112.0)["face_cpu"] == 2
        assert sup.reconcile_adaptive_scaling_once(now=116.0)["face_cpu"] == 2
        assert sup.reconcile_adaptive_scaling_once(now=117.0)["face_cpu"] == 6

        # Idle-tail hold: when face_cpu finishes all work, holds boosted slots for 8s before shrinking
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM jobs WHERE lane = 'face_cpu'")
        assert sup.reconcile_adaptive_scaling_once(now=118.0)["face_cpu"] == 6
        assert sup.reconcile_adaptive_scaling_once(now=125.0)["face_cpu"] == 6
        assert sup.reconcile_adaptive_scaling_once(now=126.0)["face_cpu"] == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Battery Governance -> Zero Boost & Immediate Scale-Down
# ---------------------------------------------------------------------------


def test_battery_power_disables_boost_and_scales_down_immediately(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        _enqueue_dummy_jobs(db, lane="face_cpu", job_type="face_detect", count=30, prefix="bat")

        power = {"on_ac": True}
        now_box = [50.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=power["on_ac"]),
            adaptive_scale_up_delay_s=0.0,
            adaptive_scale_down_hold_s=10.0,
            adaptive_cooldown_s=0.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        # Plugged in -> boosts cleanly to 6
        assert sup.reconcile_adaptive_scaling_once(now=50.0)["face_cpu"] == 6

        # Switch to battery with pause_on_battery=false: still MUST drop boost immediately!
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"pause_on_battery": "false"})
        power["on_ac"] = False
        now_box[0] = 51.0
        sup.check_system_health_once()
        assert sup.effective_lane_concurrency("face_cpu") == 2
        assert sup.is_lane_battery_paused("face_cpu") is False

        # Re-enabling pause_on_battery=true on battery pauses face_cpu and keeps zero boost
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"pause_on_battery": "true"})
        now_box[0] = 52.0
        sup.check_system_health_once()
        assert sup.is_lane_battery_paused("face_cpu") is True
        assert sup.effective_lane_concurrency("face_cpu") == 2

        # Restoring AC resumes face_cpu and allows boosting again
        power["on_ac"] = True
        now_box[0] = 60.0
        sup.check_system_health_once()
        assert sup.is_lane_battery_paused("face_cpu") is False
        assert sup.effective_lane_concurrency("face_cpu") == 6
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. Small-CPU Host Simulation & User Overrides / Quiet Profile
# ---------------------------------------------------------------------------


def test_small_cpu_host_and_user_overrides_prevent_boost(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        _enqueue_dummy_jobs(db, lane="face_cpu", job_type="face_detect", count=40, prefix="small")

        # 4-thread host -> never boosts above baseline 2
        sup_small = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=0.0,
            cpu_count_override=4,
        )
        assert sup_small.reconcile_adaptive_scaling_once(now=10.0)["face_cpu"] == 2

        # 24-thread host with explicit lane_face_cpu_concurrency override -> respects override (3)
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"lane_face_cpu_concurrency": "3"})
        sup_override = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=0.0,
            cpu_count_override=24,
        )
        assert sup_override.reconcile_adaptive_scaling_once(now=10.0)["face_cpu"] == 3

        # Clear manual override, set performance_profile=quiet -> stays at baseline 2
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM app_settings WHERE key = 'lane_face_cpu_concurrency'")
            settings_q.patch_settings(wconn, {"performance_profile": "quiet"})
        sup_quiet = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=0.0,
            cpu_count_override=24,
        )
        assert sup_quiet.reconcile_adaptive_scaling_once(now=10.0)["face_cpu"] == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. Live GET /api/pipeline/status Reflects Boosted Concurrency + Worker Thread Scaling
# ---------------------------------------------------------------------------


def test_live_pipeline_status_reports_effective_boosted_concurrency(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    app = create_app(config=cfg, db=db)
    app.state.probe_llama_in_status = False

    try:
        _enqueue_dummy_jobs(db, lane="face_cpu", job_type="face_detect", count=25, prefix="api")

        now_box = [100.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            lanes=("thumbs", "visual_embed_cpu", "face_cpu", "ocr_cpu"),
            poll_interval_s=5.0,
            settings_poll_s=60.0,
            reaper_interval_s=60.0,
            heartbeat_interval_s=60.0,
            health_poll_s=60.0,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            adaptive_scale_up_delay_s=0.0,
            adaptive_scale_down_hold_s=0.0,
            adaptive_cooldown_s=0.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        with TestClient(app) as client:
            # Before boost: baseline 2
            res0 = client.get("/api/pipeline/status")
            assert res0.status_code == 200
            lanes0 = {item["lane"]: item for item in res0.json()["lanes"]}
            assert lanes0["face_cpu"]["concurrency_limit"] == 2

            # Start supervisor (starts at 2 worker slots) and trigger adaptive boost
            # Keep jobs untouched during start by setting run_after in past only after checking?
            # Actually dummy face_detect jobs have asset_id=None so don't start processing them;
            # instead start supervisor with empty queue, then verify thread scaling on a paused-claim
            # or fast check! Let's verify both: reconcile before start + start/stop cleanup.
            with db.read_conn() as rconn:
                ver_before = settings_q.get_settings_version(rconn)

            eff = sup.reconcile_adaptive_scaling_once(now=100.0)
            assert eff["face_cpu"] == 6

            # Publishing live concurrency must NOT bump settings_version or clobber pipeline_lanes
            with db.read_conn() as rconn:
                assert settings_q.get_settings_version(rconn) == ver_before
                db_base = int(
                    rconn.execute(
                        "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'face_cpu'"
                    ).fetchone()["concurrency_limit"]
                )
                assert db_base == 2
                exported = settings_q.export_non_secret_settings(rconn)
                assert jobs_q.WORKER_EFFECTIVE_CONCURRENCY_KEY not in exported.settings

            # Live GET /api/pipeline/status immediately reports effective concurrency 6!
            res1 = client.get("/api/pipeline/status")
            assert res1.status_code == 200
            lanes1 = {item["lane"]: item for item in res1.json()["lanes"]}
            assert lanes1["face_cpu"]["concurrency_limit"] == 6

            # If a user changes pipeline_lanes baseline directly before next worker tick,
            # API immediately honors the new DB baseline instead of stale worker payload.
            with db.write_tx() as wconn:
                jobs_q.set_lane_concurrency(wconn, "face_cpu", 3)
            res_changed = client.get("/api/pipeline/status")
            assert res_changed.status_code == 200
            lanes_changed = {item["lane"]: item for item in res_changed.json()["lanes"]}
            assert lanes_changed["face_cpu"]["concurrency_limit"] == 3

            # Restore baseline 2, re-boost, then test stale TTL expiry fallback
            with db.write_tx() as wconn:
                jobs_q.set_lane_concurrency(wconn, "face_cpu", 2)
            sup.reconcile_adaptive_scaling_once(now=101.0)
            res_boosted = client.get("/api/pipeline/status")
            assert {item["lane"]: item for item in res_boosted.json()["lanes"]}["face_cpu"][
                "concurrency_limit"
            ] == 6

            with db.write_tx() as wconn:
                raw = settings_q.get_setting(wconn, jobs_q.WORKER_EFFECTIVE_CONCURRENCY_KEY)
                assert raw is not None
                stale_obj: dict[str, Any] = json.loads(raw)
                stale_obj["updated_at_ms"] = jobs_q.current_time_ms() - (
                    jobs_q.WORKER_EFFECTIVE_CONCURRENCY_TTL_MS + 10_000
                )
                wconn.execute(
                    "UPDATE app_settings SET value_json = ? WHERE key = ?",
                    (json.dumps(stale_obj), jobs_q.WORKER_EFFECTIVE_CONCURRENCY_KEY),
                )
            res_stale = client.get("/api/pipeline/status")
            assert {item["lane"]: item for item in res_stale.json()["lanes"]}["face_cpu"][
                "concurrency_limit"
            ] == 2

            # Clean shutdown clears worker_effective_concurrency
            with db.write_tx() as wconn:
                wconn.execute("DELETE FROM jobs")
            sup.start()
            try:
                assert sup.active_worker_count("face_cpu") == 2
                # Enqueue future-proof work? No, test real thread pool scaling up & down cleanly:
                # Pause nothing; inject jobs with a tiny sleep? Better: start supervisor with
                # 6 queued jobs in thumbs? No, just verify face_cpu spawns 6 threads on boost!
                with db.write_tx() as wconn:
                    for i in range(12):
                        jobs_q.enqueue_job(
                            wconn,
                            lane="face_cpu",
                            job_type="face_detect",
                            dedupe_key=f"live_thr:{i}",
                            run_after_ms=0,
                            payload={},
                        )
                # Freeze worker claiming by pausing nothing — immediately reconcile before poll wakes
                sup.reconcile_adaptive_scaling_once(now=110.0)
                assert sup.active_worker_count("face_cpu") == 6
                assert sup.context.face_intra_op_threads_override == 3
                assert sup.context.face_engine_pool_size == 2

                # Wait briefly and verify stop() clears worker_effective_concurrency
                time.sleep(0.05)
            finally:
                sup.stop()

            with db.read_conn() as rconn:
                assert settings_q.get_setting(rconn, jobs_q.WORKER_EFFECTIVE_CONCURRENCY_KEY) is None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. ONNXFaceEngine Bounded Session Pool & Stale Thread Eviction (CPU-only)
# ---------------------------------------------------------------------------


def test_onnx_face_engine_bounded_pool_and_stale_eviction(tmp_path: Path) -> None:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    models_dir = str((cfg.data_dir / "models" / "buffalo_l").resolve())

    try:
        # Baseline pool_size=1 at 4 threads
        e1 = faces_handler._get_default_face_engine(cfg, 4, pool_size=1)
        e2 = faces_handler._get_default_face_engine(cfg, 4, pool_size=1)
        assert e1 is e2
        assert e1.intra_op_threads == 4
        assert all(p[0] == "CPUExecutionProvider" for p in e1.providers)

        # Boosted pool_size=2 at 3 threads -> evicts old (models_dir, 4) and round-robins across 2
        b1 = faces_handler._get_default_face_engine(cfg, 3, pool_size=2)
        b2 = faces_handler._get_default_face_engine(cfg, 3, pool_size=2)
        b3 = faces_handler._get_default_face_engine(cfg, 3, pool_size=2)
        assert b1 is not b2
        assert b3 is b1
        assert b1.intra_op_threads == 3
        assert b2.intra_op_threads == 3
        assert all(p[0] == "CPUExecutionProvider" for p in b1.providers)
        assert (models_dir, 4) not in faces_handler._ENGINE_CACHE
        assert len(faces_handler._ENGINE_CACHE[(models_dir, 3)]) == 2

        # Scaling back down shrinks pool cleanly without keeping extra sessions
        s1 = faces_handler._get_default_face_engine(cfg, 3, pool_size=1)
        s2 = faces_handler._get_default_face_engine(cfg, 3, pool_size=1)
        assert s1 is s2
        assert len(faces_handler._ENGINE_CACHE[(models_dir, 3)]) == 1
    finally:
        with faces_handler._ENGINE_LOCK:
            for k in list(faces_handler._ENGINE_CACHE):
                if k[0] == models_dir:
                    faces_handler._ENGINE_CACHE.pop(k, None)
