"""Comprehensive tests for SSD-Aware Thermal Governor, Warm-Zone Pacing, and No-Double-Heat."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import SystemHealthOut
from mirrormere.worker.supervisor import (
    THERMAL_GOVERNED_LANES,
    WorkerSupervisor,
    compute_effective_vlm_cooldown_seconds,
    evaluate_thermal_state,
)
from mirrormere.worker.thermals import (
    ThermalSnapshot,
    _is_nvidia_dgpu_suspended,
    read_system_thermals,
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


def _enqueue_jobs(db: Database, *, lane: str, job_type: str, count: int, prefix: str) -> None:
    with db.write_tx() as wconn:
        for i in range(count):
            jobs_q.enqueue_job(
                wconn,
                lane=lane,
                job_type=job_type,
                dedupe_key=f"{prefix}:{lane}:{i}",
                payload={"idx": i},
            )


def _ac_health(*, on_ac: bool = True) -> SystemHealthOut:
    return SystemHealthOut(
        on_ac_power=on_ac,
        battery_pct=100 if on_ac else 50,
        disk_free_gib=250.0,
        ram_used_pct=40.0,
        warnings=[],
    )


def _write_hwmon(
    root: Path,
    idx: int,
    name: str,
    temps: list[tuple[int, str | None, int]],
) -> None:
    hw = root / f"hwmon{idx}"
    hw.mkdir(parents=True, exist_ok=True)
    (hw / "name").write_text(f"{name}\n", encoding="utf-8")
    for ch, label, millideg in temps:
        (hw / f"temp{ch}_input").write_text(f"{millideg}\n", encoding="utf-8")
        if label is not None:
            (hw / f"temp{ch}_label").write_text(f"{label}\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Cross-Platform Thermal Sensor Reader (hwmon, thermal_zone, nvidia-smi, PCI)
# ---------------------------------------------------------------------------


def test_read_system_thermals_parses_mock_linux_hwmon_and_nvidia_fallback(tmp_path: Path) -> None:
    hwmon = tmp_path / "hwmon"
    tz = tmp_path / "thermal"
    pci = tmp_path / "pci"

    # k10temp CPU with Tctl
    _write_hwmon(hwmon, 0, "k10temp", [(1, "Tctl", 68375), (2, "Tccd1", 64000)])
    # Two NVMe drives (Samsung 990 PRO style: Composite + Sensor 2 controller)
    _write_hwmon(hwmon, 1, "nvme", [(1, "Composite", 41850), (2, "Sensor 2", 54850)])
    _write_hwmon(hwmon, 2, "nvme", [(1, "Composite", 48200), (2, "Sensor 1", 46000)])
    # amdgpu fallback
    _write_hwmon(hwmon, 3, "amdgpu", [(1, "edge", 61000)])

    fixed_now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)

    # With nvidia-smi returning 72.4°C -> prefers nvidia-smi for gpu_temp_c
    snap_nv = read_system_thermals(
        hwmon_root=hwmon,
        thermal_zone_root=tz,
        pci_devices_root=pci,
        nvidia_smi_runner=lambda: 72.4,
        now_utc=fixed_now,
    )
    assert snap_nv.cpu_temp_c == 68.4
    assert snap_nv.gpu_temp_c == 72.4
    assert snap_nv.nvme_temp_c == 48.2  # Max of Composite across both NVMe drives
    assert snap_nv.max_compute_temp_c == 72.4
    assert snap_nv.captured_at == "2026-12-23T12:00:00Z"

    # When nvidia-smi returns None -> falls back to amdgpu edge
    snap_amd = read_system_thermals(
        hwmon_root=hwmon,
        thermal_zone_root=tz,
        pci_devices_root=pci,
        nvidia_smi_runner=lambda: None,
        now_utc=fixed_now,
    )
    assert snap_amd.cpu_temp_c == 68.4
    assert snap_amd.gpu_temp_c == 61.0
    assert snap_amd.max_compute_temp_c == 68.4
    assert snap_amd.nvme_temp_c == 48.2


def test_read_system_thermals_handles_missing_sensors_bogus_values_and_sleeping_dgpu(
    tmp_path: Path,
) -> None:
    # Completely empty directories (macOS / Windows / sandbox) -> clean Nones, never raises
    snap_empty = read_system_thermals(
        hwmon_root=tmp_path / "missing_hwmon",
        thermal_zone_root=tmp_path / "missing_tz",
        pci_devices_root=tmp_path / "missing_pci",
        allow_nvidia_smi=False,
    )
    assert snap_empty.cpu_temp_c is None
    assert snap_empty.gpu_temp_c is None
    assert snap_empty.nvme_temp_c is None
    assert snap_empty.max_compute_temp_c is None
    assert snap_empty.captured_at.endswith("Z")

    # Bogus NVMe sensor readings outside [10, 110] are filtered out; fallback to thermal_zone for CPU
    hwmon = tmp_path / "hwmon"
    _write_hwmon(hwmon, 0, "nvme", [(1, "Sensor 1", -273000), (2, "Sensor 2", 127000)])
    _write_hwmon(hwmon, 1, "nvme", [(1, None, 53500)])

    tz = tmp_path / "thermal"
    (tz / "thermal_zone0").mkdir(parents=True)
    (tz / "thermal_zone0" / "type").write_text("iwlwifi_1\n", encoding="utf-8")
    (tz / "thermal_zone0" / "temp").write_text("95000\n", encoding="utf-8")
    (tz / "thermal_zone1").mkdir(parents=True)
    (tz / "thermal_zone1" / "type").write_text("x86_pkg_temp\n", encoding="utf-8")
    (tz / "thermal_zone1" / "temp").write_text("64200\n", encoding="utf-8")
    (tz / "thermal_zone2").mkdir(parents=True)
    (tz / "thermal_zone2" / "type").write_text("acpitz\n", encoding="utf-8")
    (tz / "thermal_zone2" / "temp").write_text("-10000\n", encoding="utf-8")

    snap = read_system_thermals(
        hwmon_root=hwmon,
        thermal_zone_root=tz,
        pci_devices_root=tmp_path / "missing_pci",
        allow_nvidia_smi=False,
    )
    assert snap.cpu_temp_c == 64.2
    assert snap.nvme_temp_c == 53.5
    assert snap.gpu_temp_c is None
    assert snap.max_compute_temp_c == 64.2

    # Suspended NVIDIA dGPU detection via PCI runtime_status
    pci = tmp_path / "pci"
    gpu_dev = pci / "0000:65:00.0"
    (gpu_dev / "power").mkdir(parents=True)
    (gpu_dev / "vendor").write_text("0x10de\n", encoding="utf-8")
    (gpu_dev / "class").write_text("0x030000\n", encoding="utf-8")
    (gpu_dev / "power" / "runtime_status").write_text("suspended\n", encoding="utf-8")
    assert _is_nvidia_dgpu_suspended(pci) is True

    (gpu_dev / "power" / "runtime_status").write_text("active\n", encoding="utf-8")
    assert _is_nvidia_dgpu_suspended(pci) is False


# ---------------------------------------------------------------------------
# 2. CPU/GPU Hysteresis & Respecting User-Manually-Paused Lanes
# ---------------------------------------------------------------------------


def test_cpu_gpu_hysteresis_pauses_and_resumes_without_unpausing_user_paused_lane(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        # User manually pauses ocr_cpu beforehand
        with db.write_tx() as wconn:
            jobs_q.pause_lane(wconn, "ocr_cpu")

        current_snap = [
            ThermalSnapshot(
                cpu_temp_c=65.0, gpu_temp_c=60.0, nvme_temp_c=40.0, max_compute_temp_c=65.0
            )
        ]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: current_snap[0],
        )

        # Normal state at 65°C and at 78°C (below 79°C warm margin for 85°C default ceiling)
        st0 = sup.check_thermals_once(now=10.0)
        assert st0.state == "normal"
        assert st0.max_cpu_gpu_c == 85
        assert st0.resume_cpu_gpu_c == 77
        assert st0.paused_lanes == []

        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=78.0, gpu_temp_c=70.0, nvme_temp_c=41.0, max_compute_temp_c=78.0
        )
        st_boost_ok = sup.check_thermals_once(now=12.0)
        assert st_boost_ok.state == "normal"
        assert st_boost_ok.paused_lanes == []

        # 1st reading >= 85°C ceiling -> debounced to warm (does NOT hard-pause queues on a single blip)
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=86.0, gpu_temp_c=74.0, nvme_temp_c=42.0, max_compute_temp_c=86.0
        )
        st_tick1 = sup.check_thermals_once(now=15.0)
        assert st_tick1.state == "warm"
        assert st_tick1.paused_lanes == []

        # 2nd consecutive reading >= 85°C ceiling -> throttled; pauses running heavy lanes but NOT ui_urgent/thumbs/ingest_fast
        st1 = sup.check_thermals_once(now=20.0)
        assert st1.state == "throttled"
        assert "86°C" in (st1.reason or "")
        assert "77°C" in (st1.reason or "")
        assert "ocr_cpu" not in st1.paused_lanes  # Was already manually paused!
        expected_thermal_paused = sorted(set(THERMAL_GOVERNED_LANES) - {"ocr_cpu"})
        assert st1.paused_lanes == expected_thermal_paused

        with db.read_conn() as rconn:
            states = {
                str(r["lane"]): str(r["state"])
                for r in rconn.execute("SELECT lane, state FROM pipeline_lanes").fetchall()
            }
        assert states["ui_urgent"] == "running"
        assert states["ingest_fast"] == "running"
        assert states["thumbs"] == "running"
        for lane in THERMAL_GOVERNED_LANES:
            assert states[lane] == "paused_user"

        # Cool to 81°C -> still inside hysteresis band (> 77°C), MUST stay throttled!
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=81.0, gpu_temp_c=72.0, nvme_temp_c=42.0, max_compute_temp_c=81.0
        )
        st2 = sup.check_thermals_once(now=25.0)
        assert st2.state == "throttled"
        assert st2.paused_lanes == expected_thermal_paused

        # Cool to 77°C (<= 85 - 8) -> exits throttled, auto-resumes thermal-paused lanes ONLY!
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=77.0, gpu_temp_c=68.0, nvme_temp_c=40.0, max_compute_temp_c=77.0
        )
        st3 = sup.check_thermals_once(now=30.0)
        assert st3.state == "normal"
        assert st3.paused_lanes == []

        with db.read_conn() as rconn:
            states_after = {
                str(r["lane"]): str(r["state"])
                for r in rconn.execute("SELECT lane, state FROM pipeline_lanes").fetchall()
            }
        for lane in expected_thermal_paused:
            assert states_after[lane] == "running"
        assert states_after["ocr_cpu"] == "paused_user"  # User manual pause preserved!
    finally:
        db.close()


def test_cpu_gpu_single_spike_debounce_and_raise_limit_immediate_resume(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        # Pure evaluation debounce check: 1 hot tick stays warm; 2 consecutive hot ticks throttle
        hot_snap = ThermalSnapshot(
            cpu_temp_c=87.0, gpu_temp_c=70.0, nvme_temp_c=42.0, max_compute_temp_c=87.0
        )
        assert evaluate_thermal_state(hot_snap, compute_hot_ticks=1)[0] == "warm"
        assert evaluate_thermal_state(hot_snap, compute_hot_ticks=2)[0] == "throttled"

        current_snap = [hot_snap]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: current_snap[0],
        )

        # Brief 1-tick Ryzen turbo spike (87°C) followed by 74°C NEVER pauses lanes
        st_spike1 = sup.check_thermals_once(now=10.0)
        assert st_spike1.state == "warm"
        assert st_spike1.paused_lanes == []

        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=74.0, gpu_temp_c=65.0, nvme_temp_c=42.0, max_compute_temp_c=74.0
        )
        st_cool = sup.check_thermals_once(now=15.0)
        assert st_cool.state == "normal"
        assert st_cool.paused_lanes == []

        # Another isolated 87°C spike still debounces because streak reset to 0
        current_snap[0] = hot_snap
        st_spike2 = sup.check_thermals_once(now=20.0)
        assert st_spike2.state == "warm"
        assert st_spike2.paused_lanes == []

        # Sustained 2nd consecutive tick at 87°C enters throttled & pauses heavy lanes
        st_sustained = sup.check_thermals_once(now=25.0)
        assert st_sustained.state == "throttled"
        assert sorted(st_sustained.paused_lanes) == sorted(THERMAL_GOVERNED_LANES)

        # Raising thermal_max_cpu_gpu_c from 85 -> 90 immediately clears throttled hold & resumes lanes!
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"thermal_max_cpu_gpu_c": "90"})
        assert sup.reload_settings_if_changed() is True
        assert sup.runtime_config.thermal_max_cpu_gpu_c == 90
        assert sup.thermal_state == "warm"  # 87°C >= 90 - 6 = 84°C warm zone, not throttled
        assert sup.last_thermal_status is not None
        assert sup.last_thermal_status.max_cpu_gpu_c == 90
        assert sup.last_thermal_status.resume_cpu_gpu_c == 82
        assert sup.last_thermal_status.paused_lanes == []

        with db.read_conn() as rconn:
            for lane in THERMAL_GOVERNED_LANES:
                row = rconn.execute(
                    "SELECT state FROM pipeline_lanes WHERE lane = ?", (lane,)
                ).fetchone()
                assert str(row["state"]) == "running"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. NVMe SSD Protection (Independent Ceiling & Dual-Sensor Hysteresis)
# ---------------------------------------------------------------------------


def test_nvme_ssd_protection_pauses_even_when_cpu_is_cool_and_resumes_at_52c(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        current_snap = [
            ThermalSnapshot(
                cpu_temp_c=55.0, gpu_temp_c=50.0, nvme_temp_c=59.0, max_compute_temp_c=55.0
            )
        ]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: current_snap[0],
        )

        # SSD hits 59°C while CPU is cool (55°C) -> pauses heavy lanes!
        st1 = sup.check_thermals_once(now=10.0)
        assert st1.state == "throttled"
        assert "SSD 59°C" in (st1.reason or "")
        assert "52°C" in (st1.reason or "")
        assert sorted(st1.paused_lanes) == sorted(THERMAL_GOVERNED_LANES)

        # SSD cools to 55°C -> still > 52°C, stays throttled
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=50.0, gpu_temp_c=48.0, nvme_temp_c=55.0, max_compute_temp_c=50.0
        )
        st2 = sup.check_thermals_once(now=15.0)
        assert st2.state == "throttled"

        # SSD cools to 52°C (<= 58 - 6) -> auto-resumes heavy lanes!
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=50.0, gpu_temp_c=48.0, nvme_temp_c=52.0, max_compute_temp_c=50.0
        )
        st3 = sup.check_thermals_once(now=20.0)
        assert st3.state in ("normal", "warm")
        assert st3.paused_lanes == []

        with db.read_conn() as rconn:
            for lane in THERMAL_GOVERNED_LANES:
                row = rconn.execute(
                    "SELECT state FROM pipeline_lanes WHERE lane = ?", (lane,)
                ).fetchone()
                assert str(row["state"]) == "running"

        # Dual-sensor hysteresis: if BOTH CPU and SSD were hot, stays throttled until BOTH cool
        st_both, _ = evaluate_thermal_state(
            ThermalSnapshot(cpu_temp_c=87.0, nvme_temp_c=60.0, max_compute_temp_c=87.0),
            previous_state="normal",
            guard_enabled=True,
            max_cpu_gpu_c=85,
            max_nvme_c=58,
        )
        assert st_both == "throttled"
        # CPU cooled to 75°C, SSD still 54°C (> 52°C) -> stays throttled
        st_still, _ = evaluate_thermal_state(
            ThermalSnapshot(cpu_temp_c=75.0, nvme_temp_c=54.0, max_compute_temp_c=75.0),
            previous_state="throttled",
            guard_enabled=True,
            max_cpu_gpu_c=85,
            max_nvme_c=58,
        )
        assert st_still == "throttled"
        # Both cooled (CPU 75°C <= 77, SSD 51°C <= 52) -> normal
        st_clear, _ = evaluate_thermal_state(
            ThermalSnapshot(cpu_temp_c=75.0, nvme_temp_c=51.0, max_compute_temp_c=75.0),
            previous_state="throttled",
            guard_enabled=True,
            max_cpu_gpu_c=85,
            max_nvme_c=58,
        )
        assert st_clear == "normal"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Warm-Zone Proactive Prevention (Drops CPU Boost & Doubles VLM Cooldown)
# ---------------------------------------------------------------------------


def test_warm_zone_drops_adaptive_cpu_boost_and_doubles_vlm_cooldown(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        _enqueue_jobs(db, lane="face_cpu", job_type="face_detect", count=40, prefix="warm")
        current_snap = [
            ThermalSnapshot(
                cpu_temp_c=60.0, gpu_temp_c=55.0, nvme_temp_c=42.0, max_compute_temp_c=60.0
            )
        ]
        now_box = [100.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: current_snap[0],
            adaptive_scale_up_delay_s=0.0,
            adaptive_scale_down_hold_s=10.0,
            adaptive_cooldown_s=0.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        # Normal state -> face_cpu boosts to 6, effective VLM cooldown is 3.0s
        st_norm = sup.check_thermals_once(now=100.0)
        assert st_norm.state == "normal"
        assert sup.reconcile_adaptive_scaling_once(now=100.0)["face_cpu"] == 6
        assert sup.effective_vlm_cooldown_seconds() == 3.0

        # Enter warm zone (80°C >= 85 - 6 = 79°C) -> IMMEDIATELY drops CPU boost to baseline 2 & doubles VLM cooldown to 6.0s
        current_snap[0] = ThermalSnapshot(
            cpu_temp_c=80.0, gpu_temp_c=72.0, nvme_temp_c=44.0, max_compute_temp_c=80.0
        )
        now_box[0] = 105.0
        st_warm = sup.check_thermals_once(now=105.0)
        assert st_warm.state == "warm"
        assert sup.effective_lane_concurrency("face_cpu") == 2
        assert st_warm.effective_vlm_cooldown_seconds == 6.0
        assert sup.effective_vlm_cooldown_seconds() == 6.0
        # Heavy lanes stay running in warm zone (proactive prevention, not hard pause)
        assert st_warm.paused_lanes == []

        # Also verify warm zone when user sets vlm_cooldown_seconds=0.0 -> min 4.0s while guard is on
        assert (
            compute_effective_vlm_cooldown_seconds(
                base_cooldown_s=0.0,
                thermal_state="warm",
                thermal_guard_enabled=True,
                performance_profile="auto",
            )
            == 4.0
        )
        # Quiet profile forces at least 6.0s even in normal state
        assert (
            compute_effective_vlm_cooldown_seconds(
                base_cooldown_s=3.0,
                thermal_state="normal",
                thermal_guard_enabled=True,
                performance_profile="quiet",
            )
            == 6.0
        )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5. No-Double-Heat Coordination (Active vlm_local Suppresses CPU Boost)
# ---------------------------------------------------------------------------


def test_no_double_heat_active_vlm_suppresses_cpu_boost_and_pausing_vlm_reenables_it(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        _enqueue_jobs(db, lane="face_cpu", job_type="face_detect", count=40, prefix="ndh")
        _enqueue_jobs(db, lane="vlm_local", job_type="vlm_tag", count=10, prefix="ndh")

        now_box = [100.0]
        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: ThermalSnapshot(
                cpu_temp_c=55.0, gpu_temp_c=50.0, nvme_temp_c=38.0, max_compute_temp_c=55.0
            ),
            adaptive_scale_up_delay_s=0.0,
            adaptive_scale_down_hold_s=10.0,
            adaptive_cooldown_s=0.0,
            cpu_count_override=24,
            clock=lambda: now_box[0],
        )

        # Active vlm_local (running + queued jobs) -> face_cpu held at baseline 2!
        assert sup.reconcile_adaptive_scaling_once(now=100.0)["face_cpu"] == 2

        # Pause vlm_local -> reloads settings -> face_cpu boosts immediately to 6!
        with db.write_tx() as wconn:
            jobs_q.pause_lane(wconn, "vlm_local")
        sup.reload_settings_if_changed()
        assert sup.reconcile_adaptive_scaling_once(now=105.0)["face_cpu"] == 6

        # Resume vlm_local -> drops face_cpu back to baseline 2 immediately!
        with db.write_tx() as wconn:
            jobs_q.resume_lane(wconn, "vlm_local")
        sup.reload_settings_if_changed()
        assert sup.reconcile_adaptive_scaling_once(now=110.0)["face_cpu"] == 2

        # Drain vlm_local jobs -> face_cpu boosts back to 6!
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM jobs WHERE lane = 'vlm_local'")
        assert sup.reconcile_adaptive_scaling_once(now=115.0)["face_cpu"] == 6
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. Interruptible VLM Cool-Down Pacing
# ---------------------------------------------------------------------------


def test_vlm_cooldown_pacing_is_immediately_interruptible_on_stop_event(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"vlm_cooldown_seconds": "10.0"})

        sup = WorkerSupervisor(
            db,
            cfg,
            enable_watchers=False,
            apply_nice=False,
            health_provider=lambda: _ac_health(on_ac=True),
            thermal_provider=lambda: ThermalSnapshot(cpu_temp_c=55.0, max_compute_temp_c=55.0),
        )
        assert sup.effective_vlm_cooldown_seconds() == 10.0

        slot_stop = threading.Event()
        timer = threading.Timer(0.05, slot_stop.set)
        timer.start()
        try:
            t0 = time.monotonic()
            sup.wait_vlm_cooldown(slot_stop, chunk_s=0.1)
            elapsed = time.monotonic() - t0
        finally:
            timer.cancel()

        # Interrupted immediately by stop_event instead of blocking for 10 seconds
        assert elapsed < 0.5

        # Short normal cooldown runs to completion cleanly
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"vlm_cooldown_seconds": "0.1"})
        sup.reload_settings_if_changed()
        fresh_stop = threading.Event()
        t0 = time.monotonic()
        waited = sup.wait_vlm_cooldown(fresh_stop, chunk_s=0.05)
        assert waited >= 0.08
        assert (time.monotonic() - t0) < 0.5
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. Settings API Validation, Persistence & Pipeline Status Thermal Telemetry
# ---------------------------------------------------------------------------


def test_settings_api_thermal_validation_and_pipeline_status_telemetry(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    app = create_app(config=cfg, db=db)
    app.state.probe_llama_in_status = False

    try:
        with TestClient(app) as client:
            # Fetch CSRF token via bootstrap
            boot = client.get("/api/bootstrap")
            assert boot.status_code == 200
            csrf = boot.json()["csrf_token"]
            headers = {"X-Mirrormere-CSRF": csrf}

            # Default settings appear cleanly in GET /api/settings (default CPU/GPU ceiling is 85°C)
            res_get = client.get("/api/settings")
            assert res_get.status_code == 200
            body = res_get.json()
            assert body["settings"]["thermal_guard_enabled"] == "true"
            assert body["settings"]["thermal_max_cpu_gpu_c"] == "85"
            assert body["settings"]["thermal_max_nvme_c"] == "58"
            assert body["settings"]["vlm_cooldown_seconds"] == "3.0"
            v0 = body["settings_version"]

            # Reject out-of-range values with HTTP 400 (allowed CPU/GPU range is 60-95°C)
            for bad_patch in (
                {"thermal_max_cpu_gpu_c": "59"},
                {"thermal_max_cpu_gpu_c": "96"},
                {"thermal_max_cpu_gpu_c": "75.5"},
                {"thermal_max_nvme_c": "44"},
                {"thermal_max_nvme_c": "71"},
                {"vlm_cooldown_seconds": "-1"},
                {"vlm_cooldown_seconds": "31"},
                {"vlm_cooldown_seconds": "not-a-number"},
            ):
                bad = client.patch("/api/settings", json={"updates": bad_patch}, headers=headers)
                assert bad.status_code == 400, f"Expected 400 for {bad_patch}, got {bad.status_code}"

            # Upper ceiling 95°C is accepted cleanly
            max_ok = client.patch(
                "/api/settings",
                json={"updates": {"thermal_max_cpu_gpu_c": "95"}},
                headers=headers,
            )
            assert max_ok.status_code == 200
            assert max_ok.json()["settings"]["thermal_max_cpu_gpu_c"] == "95"
            v1 = max_ok.json()["settings_version"]
            assert v1 == v0 + 1

            # Valid PATCH persists custom user value & bumps settings_version (not overwritten by default 85)
            ok = client.patch(
                "/api/settings",
                json={
                    "updates": {
                        "thermal_guard_enabled": "true",
                        "thermal_max_cpu_gpu_c": "80",
                        "thermal_max_nvme_c": "56",
                        "vlm_cooldown_seconds": "4.5",
                    }
                },
                headers=headers,
            )
            assert ok.status_code == 200
            patched = ok.json()
            assert patched["settings_version"] == v1 + 1
            assert patched["settings"]["thermal_max_cpu_gpu_c"] == "80"
            assert patched["settings"]["thermal_max_nvme_c"] == "56"
            assert patched["settings"]["vlm_cooldown_seconds"] == "4.5"
            assert client.get("/api/settings").json()["settings"]["thermal_max_cpu_gpu_c"] == "80"

            # Publish thermal telemetry via supervisor and inspect GET /api/pipeline/status
            sup = WorkerSupervisor(
                db,
                cfg,
                enable_watchers=False,
                apply_nice=False,
                health_provider=lambda: _ac_health(on_ac=True),
                thermal_provider=lambda: ThermalSnapshot(
                    cpu_temp_c=64.0,
                    gpu_temp_c=62.0,
                    nvme_temp_c=57.0,
                    max_compute_temp_c=64.0,
                    captured_at="2026-12-23T12:00:00Z",
                ),
            )
            sup.check_thermals_once(now=100.0)

            st_res = client.get("/api/pipeline/status")
            assert st_res.status_code == 200
            st_json = st_res.json()
            thermal = st_json["thermal_status"]
            assert thermal is not None
            assert thermal["guard_enabled"] is True
            assert thermal["state"] == "throttled"  # SSD 57 >= 56 ceiling!
            assert thermal["nvme_temp_c"] == 57.0
            assert thermal["max_nvme_c"] == 56
            assert thermal["resume_nvme_c"] == 50
            assert thermal["vlm_cooldown_seconds"] == 4.5
            assert "vlm_local" in thermal["paused_lanes"]

            # worker_thermal_status must be excluded from portable settings exports
            exp = client.get("/api/settings/export")
            assert exp.status_code == 200
            assert jobs_q.WORKER_THERMAL_STATUS_KEY not in exp.json()["settings"]

            # Turning off thermal_guard_enabled while throttled auto-resumes thermal-paused lanes
            off_res = client.patch(
                "/api/settings",
                json={"updates": {"thermal_guard_enabled": "false"}},
                headers=headers,
            )
            assert off_res.status_code == 200
            sup.reload_settings_if_changed()
            assert sup.thermal_state == "normal"
            st_after_off = client.get("/api/pipeline/status").json()
            assert st_after_off["thermal_status"]["guard_enabled"] is False
            assert st_after_off["thermal_status"]["state"] == "normal"
            assert st_after_off["thermal_status"]["paused_lanes"] == []

            # Stale TTL expiry (>60s) returns thermal_status=None cleanly
            with db.write_tx() as wconn:
                raw = settings_q.get_setting(wconn, jobs_q.WORKER_THERMAL_STATUS_KEY)
                assert raw is not None
                stale: dict[str, Any] = json.loads(raw)
                stale["updated_at_ms"] = jobs_q.current_time_ms() - (
                    jobs_q.WORKER_THERMAL_STATUS_TTL_MS + 10_000
                )
                wconn.execute(
                    "UPDATE app_settings SET value_json = ? WHERE key = ?",
                    (json.dumps(stale), jobs_q.WORKER_THERMAL_STATUS_KEY),
                )
            assert client.get("/api/pipeline/status").json()["thermal_status"] is None
    finally:
        db.close()
