"""Targeted tests for face clustering starvation/non-blocking lock fixes and per-lane Done counts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from mirrormere.api.app import create_app
from mirrormere.api.routes.pipeline import pipeline_status_fingerprint
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate
from mirrormere.worker.handlers import faces as faces_handler
from mirrormere.worker.handlers.faces import (
    FACE_CLUSTER_PRIORITY,
    DetectedFace,
    maybe_enqueue_face_cluster,
    process_face_detect,
    run_face_clustering,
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


def _unit_vec(seed: int, noise_scale: float = 0.0, base: np.ndarray | None = None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(512).astype(np.float32)
    noise /= np.linalg.norm(noise)
    v = noise if base is None else base.astype(np.float32) + noise * float(noise_scale)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _frontal_landmarks(bx: float, by: float, bw: float, bh: float) -> list[list[float]]:
    return [
        [bx + bw * 0.30, by + bh * 0.38],
        [bx + bw * 0.70, by + bh * 0.38],
        [bx + bw * 0.50, by + bh * 0.58],
        [bx + bw * 0.35, by + bh * 0.78],
        [bx + bw * 0.65, by + bh * 0.78],
    ]


def _make_textured_photo(path: Path, *, seed: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), color=(40, 55, 75))
    draw = ImageDraw.Draw(img)
    step = 16
    for y in range(0, 480, step):
        for x in range(0, 640, step):
            if ((x // step) + (y // step) + seed) % 2 == 0:
                draw.rectangle([x, y, x + 10, y + 10], fill=(220, 195, 165))
    img.save(path, format="JPEG", quality=92)
    return path


def _insert_asset(conn: Any, library_id: int, rel_path: str) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 150000, 1700000000000000000,
                640, 480, 1.3333, '2024-06-15T12:00:00.000Z', 2024, 6, 15)
        RETURNING id
        """,
        (library_id, rel_path, dir_path, filename, stem, ext),
    )
    return int(cur.fetchone()["id"])


def _insert_face(conn: Any, asset_id: int, vec: np.ndarray, *, quality: float = 0.9) -> int:
    return faces_q.upsert_face_detection(
        conn,
        asset_id=asset_id,
        bbox_x=0.2,
        bbox_y=0.2,
        bbox_w=0.3,
        bbox_h=0.4,
        landmarks_5pt=_frontal_landmarks(0.2, 0.2, 0.3, 0.4),
        det_score=0.95,
        quality_score=quality,
        embedding_f32=vec.tobytes(),
        cluster_eligible=True,
        face_pixel_size=160,
    )


def test_enqueue_job_priority_upgrade_on_dedupe_and_recluster(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            # Queue a backlog of face_detect jobs at priority=150
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            a1 = _insert_asset(wconn, lib.id, "p1.jpg")
            jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_detect",
                dedupe_key=f"face_detect:{a1}",
                priority=150,
                asset_id=a1,
            )

            # Enqueue face_cluster:global at legacy low priority=200
            jid1, created1 = jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_cluster",
                dedupe_key="face_cluster:global",
                priority=200,
            )
            assert created1 is True

            # Lower-priority (larger integer) caller must NOT downgrade existing priority
            jid2, created2 = jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_cluster",
                dedupe_key="face_cluster:global",
                priority=250,
            )
            assert (jid2, created2) == (jid1, False)
            row = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid1,)).fetchone()
            assert int(row["priority"]) == 200

            # Higher-priority (smaller integer) caller upgrades queued row in-place
            jid3, created3 = jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_cluster",
                dedupe_key="face_cluster:global",
                priority=60,
            )
            assert (jid3, created3) == (jid1, False)
            row = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid1,)).fetchone()
            assert int(row["priority"]) == 60

        # POST /api/people/recluster promotes existing queued face_cluster:global to priority=50
        app = create_app(config=cfg, db=db)
        app.state.probe_llama_in_status = False
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            resp = client.post(
                "/api/people/recluster",
                headers={CSRF_HEADER: csrf},
            )
            assert resp.status_code == 200
            payload = resp.json()
            assert payload["status"] == "queued"
            assert payload["job_id"] == jid1
            assert payload["created"] is False

        with db.write_tx() as wconn:
            row = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid1,)).fetchone()
            assert int(row["priority"]) == 50

            # Worker claims promoted face_cluster:global BEFORE face_detect (150)
            claimed = jobs_q.claim_job(wconn, lane="face_cpu", worker_id="w-test")
            assert claimed is not None
            assert int(claimed["id"]) == jid1
            assert str(claimed["job_type"]) == "face_cluster"

            # Re-enqueuing while leased/running does not mutate priority or create duplicate
            jid4, created4 = jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_cluster",
                dedupe_key="face_cluster:global",
                priority=10,
            )
            assert (jid4, created4) == (jid1, False)
            row = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid1,)).fetchone()
            assert int(row["priority"]) == 50
    finally:
        db.close()


def test_progressive_face_cluster_scheduling(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    photos_dir = tmp_path / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(photos_dir)),
            )
            # Queue 10 face_detect jobs (mid-scan backlog)
            backlog_assets = []
            for idx in range(10):
                aid = _insert_asset(wconn, lib.id, f"backlog_{idx:03d}.jpg")
                backlog_assets.append(aid)
                jobs_q.enqueue_job(
                    wconn,
                    lane="face_cpu",
                    job_type="face_detect",
                    dedupe_key=f"face_detect:{aid}",
                    priority=150,
                    asset_id=aid,
                )

            # (i) With 0 clusters and 19 unassigned eligible faces: throttled (not enqueued)
            for idx in range(19):
                aid = _insert_asset(wconn, lib.id, f"init_{idx:03d}.jpg")
                _insert_face(wconn, aid, _unit_vec(100 + idx))
            assert maybe_enqueue_face_cluster(wconn) is None

            # 20th eligible unassigned face with 0 clusters -> enqueued at priority=60
            aid20 = _insert_asset(wconn, lib.id, "init_019.jpg")
            _insert_face(wconn, aid20, _unit_vec(119))
            enq = maybe_enqueue_face_cluster(wconn)
            assert enq is not None
            job_id, created = enq
            assert created is True
            row = wconn.execute("SELECT priority, dedupe_key FROM jobs WHERE id = ?", (job_id,)).fetchone()
            assert int(row["priority"]) == FACE_CLUSTER_PRIORITY == 60
            assert str(row["dedupe_key"]) == "face_cluster:global"

            # Clear job and seed an existing cluster so condition (i) no longer applies
            wconn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            first_fid = int(wconn.execute("SELECT id FROM face_detections LIMIT 1").fetchone()["id"])
            wconn.execute(
                """
                INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                VALUES ('chinese_whispers', ?, 1, 'unreviewed')
                """,
                (first_fid,),
            )

            # (ii) With existing cluster & 249 unclustered faces (and >1 face_detect queued): throttled
            for idx in range(20, 249):
                aid = _insert_asset(wconn, lib.id, f"inc_{idx:03d}.jpg")
                _insert_face(wconn, aid, _unit_vec(1000 + idx))
            assert maybe_enqueue_face_cluster(wconn) is None

            # 250th unclustered eligible face -> enqueued at priority=60
            aid250 = _insert_asset(wconn, lib.id, "inc_249.jpg")
            _insert_face(wconn, aid250, _unit_vec(1250))
            enq2 = maybe_enqueue_face_cluster(wconn)
            assert enq2 is not None
            jid2, created2 = enq2
            assert created2 is True
            row2 = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid2,)).fetchone()
            assert int(row2["priority"]) == 60

            # (iii) Single-photo / end-of-scan tail (<= 1 face_detect queued) always enqueues
            wconn.execute("DELETE FROM jobs")
            wconn.execute("UPDATE face_detections SET cluster_id = (SELECT id FROM face_clusters LIMIT 1)")
            tail_asset = _insert_asset(wconn, lib.id, "tail_001.jpg")
            _insert_face(wconn, tail_asset, _unit_vec(9999))
            # Leave 1 queued face_detect job
            jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_detect",
                dedupe_key=f"face_detect:{backlog_assets[0]}",
                priority=150,
                asset_id=backlog_assets[0],
            )
            enq3 = maybe_enqueue_face_cluster(wconn)
            assert enq3 is not None
            jid3, created3 = enq3
            assert created3 is True
            row3 = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid3,)).fetchone()
            assert int(row3["priority"]) == 60

        # End-to-end process_face_detect single-photo check: enqueues face_cluster at priority=60
        with db.write_tx() as wconn:
            wconn.execute("DELETE FROM jobs")
            photo_path = _make_textured_photo(photos_dir / "single_detect.jpg", seed=7)
            single_aid = _insert_asset(wconn, lib.id, photo_path.name)

        class _StubFaceEngine:
            model_id = "stub/face_v1"

            def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
                return [
                    DetectedFace(
                        bbox_x=0.25,
                        bbox_y=0.20,
                        bbox_w=0.35,
                        bbox_h=0.45,
                        landmarks_5pt=_frontal_landmarks(0.25, 0.20, 0.35, 0.45),
                        det_score=0.98,
                        embedding_f32=_unit_vec(4242),
                    )
                ]

        res = process_face_detect(
            db,
            cfg,
            single_aid,
            face_engine=_StubFaceEngine(),
            enqueue_downstream=True,
        )
        assert res["unassigned_eligible"] == 1
        with db.read_conn() as rconn:
            fc_job = rconn.execute(
                "SELECT priority, status FROM jobs WHERE dedupe_key = 'face_cluster:global'"
            ).fetchone()
            assert fc_job is not None
            assert int(fc_job["priority"]) == 60
            assert str(fc_job["status"]) == "queued"
    finally:
        db.close()


def test_non_blocking_face_clustering_preserves_concurrent_naming(
    tmp_path: Path, monkeypatch: Any
) -> None:
    db, _cfg = _make_env(tmp_path)
    try:
        base_a = _unit_vec(100)
        base_b = _unit_vec(200)
        face_ids_a: list[int] = []
        face_ids_b: list[int] = []

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            for idx in range(4):
                aid = _insert_asset(wconn, lib.id, f"a_{idx}.jpg")
                fid = _insert_face(
                    wconn,
                    aid,
                    _unit_vec(1000 + idx, noise_scale=0.03, base=base_a),
                    quality=0.95 - idx * 0.05,
                )
                face_ids_a.append(fid)
            for idx in range(4):
                aid = _insert_asset(wconn, lib.id, f"b_{idx}.jpg")
                fid = _insert_face(
                    wconn,
                    aid,
                    _unit_vec(2000 + idx, noise_scale=0.03, base=base_b),
                    quality=0.90 - idx * 0.05,
                )
                face_ids_b.append(fid)

        # Verify Step 1 prototype matching is skipped completely when person_prototypes == 0
        def _fail_if_called(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise AssertionError("match_face_to_people must be skipped when person_prototypes == 0")

        monkeypatch.setattr(faces_handler, "match_face_to_people", _fail_if_called)

        # Simulate concurrent user naming WHILE Chinese Whispers runs (proves no write_tx is held!)
        real_cw = faces_handler._run_chinese_whispers
        concurrent_state: dict[str, Any] = {"ran": False, "alice_id": None}

        def _cw_with_concurrent_naming(*args: Any, **kwargs: Any) -> list[int]:
            labels = real_cw(*args, **kwargs)
            if not concurrent_state["ran"]:
                concurrent_state["ran"] = True
                # Opening write_tx here proves clustering holds NO SQLite write lock during compute
                with db.write_tx() as wconn:
                    r1 = faces_q.assign_face(wconn, face_ids_a[0], new_person_name="Alice")
                    alice_id = int(r1["face"].person_id)
                    faces_q.assign_face(wconn, face_ids_a[1], person_id=alice_id)
                    concurrent_state["alice_id"] = alice_id
            return labels

        monkeypatch.setattr(faces_handler, "_run_chinese_whispers", _cw_with_concurrent_naming)

        summary = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42)
        assert concurrent_state["ran"] is True
        alice_id = concurrent_state["alice_id"]
        assert alice_id is not None

        # Remaining 2 faces of A + 4 faces of B form 2 unreviewed clusters; Alice's 2 faces untouched
        assert summary["matched_to_people"] == 0
        assert summary["clusters_created"] == 2
        assert summary["clustered_faces"] == 6

        with db.read_conn() as rconn:
            for fid in face_ids_a[:2]:
                row = rconn.execute(
                    "SELECT assignment_state, person_id, cluster_id FROM face_detections WHERE id = ?",
                    (fid,),
                ).fetchone()
                assert str(row["assignment_state"]) == "user_confirmed"
                assert int(row["person_id"]) == alice_id
                assert row["cluster_id"] is None

            clusters = rconn.execute(
                """
                SELECT id, representative_face_id, face_count
                FROM face_clusters
                WHERE status = 'unreviewed'
                ORDER BY face_count DESC
                """
            ).fetchall()
            assert [int(c["face_count"]) for c in clusters] == [4, 2]
            # Representative face for A's remaining cluster cannot be Alice's concurrently-named face
            for c in clusters:
                assert int(c["representative_face_id"]) not in set(face_ids_a[:2])
    finally:
        db.close()


def test_per_lane_succeeded_count_and_sse_fingerprint(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            assets = [_insert_asset(wconn, lib.id, f"img_{i}.jpg") for i in range(7)]

            # 3 succeeded jobs on ingest_fast
            for i in range(3):
                jid, _ = jobs_q.enqueue_job(
                    wconn,
                    lane="ingest_fast",
                    job_type="thumb_gen",
                    dedupe_key=f"thumb_gen:{assets[i]}",
                    asset_id=assets[i],
                )
                claimed = jobs_q.claim_job(wconn, lane="ingest_fast", worker_id="w1")
                assert claimed is not None and int(claimed["id"]) == jid
                assert jobs_q.complete_job(wconn, job_id=jid, worker_id="w1") is True

            # 2 succeeded + 1 queued on face_cpu
            for i in range(2):
                jid, _ = jobs_q.enqueue_job(
                    wconn,
                    lane="face_cpu",
                    job_type="face_detect",
                    dedupe_key=f"face_detect:{assets[i]}",
                    asset_id=assets[i],
                )
                claimed = jobs_q.claim_job(wconn, lane="face_cpu", worker_id="w2")
                assert claimed is not None and int(claimed["id"]) == jid
                assert jobs_q.complete_job(wconn, job_id=jid, worker_id="w2") is True

            jobs_q.enqueue_job(
                wconn,
                lane="face_cpu",
                job_type="face_detect",
                dedupe_key=f"face_detect:{assets[2]}",
                asset_id=assets[2],
            )

            # 1 dead_letter on vlm_local
            jid_vlm, _ = jobs_q.enqueue_job(
                wconn,
                lane="vlm_local",
                job_type="vlm_tag",
                dedupe_key=f"vlm_tag:{assets[0]}",
                asset_id=assets[0],
                max_attempts=1,
            )
            claimed_vlm = jobs_q.claim_job(wconn, lane="vlm_local", worker_id="w3")
            assert claimed_vlm is not None and int(claimed_vlm["id"]) == jid_vlm
            jobs_q.fail_job(
                wconn,
                job_id=jid_vlm,
                error_code="PARSE_ERROR",
                error_message="synthetic test failure",
            )

        with db.read_conn() as rconn:
            status = jobs_q.get_pipeline_status(rconn)

        lanes_by_name = {lane.lane: lane for lane in status.lanes}
        assert lanes_by_name["ingest_fast"].succeeded == 3
        assert lanes_by_name["face_cpu"].succeeded == 2
        assert lanes_by_name["face_cpu"].queued == 1
        assert lanes_by_name["vlm_local"].succeeded == 0
        assert lanes_by_name["vlm_local"].failed == 1
        assert status.counts.succeeded == 5

        # Verify SSE fingerprint changes when a lane's succeeded count changes
        fp_before = pipeline_status_fingerprint(status)
        tweaked_lanes = [
            lane.model_copy(update={"succeeded": lane.succeeded + 1})
            if lane.lane == "face_cpu"
            else lane
            for lane in status.lanes
        ]
        status_after = status.model_copy(update={"lanes": tweaked_lanes})
        fp_after = pipeline_status_fingerprint(status_after)
        assert fp_before != fp_after

        # Verify /api/pipeline/status HTTP response includes per-lane succeeded
        app = create_app(config=cfg, db=db)
        app.state.probe_llama_in_status = False
        with TestClient(app) as client:
            resp = client.get("/api/pipeline/status")
            assert resp.status_code == 200
            data = resp.json()
            api_lanes = {lane["lane"]: lane for lane in data["lanes"]}
            assert api_lanes["ingest_fast"]["succeeded"] == 3
            assert api_lanes["face_cpu"]["succeeded"] == 2
            assert api_lanes["vlm_local"]["succeeded"] == 0
    finally:
        db.close()


def test_leftover_singletons_do_not_retrigger_face_cluster_thrash_loop(tmp_path: Path) -> None:
    """Regression test: >=250 permanent singleton faces (cluster_id IS NULL) must not thrash."""
    db, _cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            # Create 260 distinct singleton faces (random 512-d unit vectors -> zero clusters >= 2)
            # plus 2 matching faces that form 1 real cluster
            base_pair = _unit_vec(777)
            for idx in range(2):
                aid = _insert_asset(wconn, lib.id, f"pair_{idx}.jpg")
                _insert_face(wconn, aid, _unit_vec(800 + idx, noise_scale=0.02, base=base_pair))

            for idx in range(260):
                aid = _insert_asset(wconn, lib.id, f"singleton_{idx:03d}.jpg")
                _insert_face(wconn, aid, _unit_vec(5000 + idx))

            # Queue backlog of face_detect jobs (simulating active bulk scan)
            backlog_assets = []
            for idx in range(5):
                aid = _insert_asset(wconn, lib.id, f"queue_{idx}.jpg")
                backlog_assets.append(aid)
                jobs_q.enqueue_job(
                    wconn,
                    lane="face_cpu",
                    job_type="face_detect",
                    dedupe_key=f"face_detect:{aid}",
                    priority=150,
                    asset_id=aid,
                )

        # Run clustering: 2 faces cluster into 1 group, 260 singletons remain cluster_id IS NULL
        summary = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42)
        assert summary["clusters_created"] == 1
        assert summary["unclustered_faces"] == 260

        with db.write_tx() as wconn:
            leftover_null = int(
                wconn.execute(
                    """
                    SELECT COUNT(*) FROM face_detections
                    WHERE cluster_eligible = 1
                      AND assignment_state = 'unassigned'
                      AND cluster_id IS NULL
                    """
                ).fetchone()[0]
            )
            assert leftover_null == 260

            # Even with 260 leftover singletons, 0 new faces -> must NOT enqueue
            assert maybe_enqueue_face_cluster(wconn) is None

            # Even if face_detect queue drains to 0, 0 new faces -> must NOT enqueue
            wconn.execute("DELETE FROM jobs WHERE job_type = 'face_detect'")
            assert maybe_enqueue_face_cluster(wconn) is None

            # Re-queue backlog of face_detect jobs and add 249 NEW faces -> still throttled!
            for aid in backlog_assets:
                jobs_q.enqueue_job(
                    wconn,
                    lane="face_cpu",
                    job_type="face_detect",
                    dedupe_key=f"face_detect:{aid}",
                    priority=150,
                    asset_id=aid,
                )
            for idx in range(249):
                aid = _insert_asset(wconn, lib.id, f"new_face_{idx:03d}.jpg")
                _insert_face(wconn, aid, _unit_vec(9000 + idx))
            assert maybe_enqueue_face_cluster(wconn) is None

            # 250th NEW face -> triggers face_cluster:global at priority=60
            aid250 = _insert_asset(wconn, lib.id, "new_face_249.jpg")
            _insert_face(wconn, aid250, _unit_vec(9249))
            enq = maybe_enqueue_face_cluster(wconn)
            assert enq is not None
            jid, created = enq
            assert created is True
            row = wconn.execute("SELECT priority FROM jobs WHERE id = ?", (jid,)).fetchone()
            assert int(row["priority"]) == 60

            # Reset jobs, run clustering to advance watermark, then verify tail triggers only with >=1 new face
            wconn.execute("DELETE FROM jobs")

        run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42)

        with db.write_tx() as wconn:
            # 0 queued face_detect & 0 new faces -> no re-trigger
            assert maybe_enqueue_face_cluster(wconn) is None
            # Add 1 new face with 0 queued face_detect (end-of-scan tail) -> triggers at priority=60
            tail_aid = _insert_asset(wconn, lib.id, "tail_new.jpg")
            _insert_face(wconn, tail_aid, _unit_vec(99999))
            enq_tail = maybe_enqueue_face_cluster(wconn)
            assert enq_tail is not None
            jid_tail, created_tail = enq_tail
            assert created_tail is True
            row_tail = wconn.execute(
                "SELECT priority FROM jobs WHERE id = ?", (jid_tail,)
            ).fetchone()
            assert int(row_tail["priority"]) == 60

            # Upgraded-DB fallback check: delete watermark setting, leave a succeeded face_cluster job
            # whose completed_at is newer than all existing faces -> old singletons do NOT re-trigger
            wconn.execute("DELETE FROM jobs")
            wconn.execute(
                "DELETE FROM app_settings WHERE key = ?",
                (faces_handler.FACE_CLUSTER_WATERMARK_KEY,),
            )
            wconn.execute(
                """
                UPDATE face_detections
                SET created_at = '2025-01-01T00:00:00.000Z'
                """
            )
            wconn.execute(
                """
                INSERT INTO jobs (
                    lane, job_type, priority, dedupe_key, payload_json,
                    status, completed_at
                )
                VALUES (
                    'face_cpu', 'face_cluster', 60, 'face_cluster:legacy', '{}',
                    'succeeded', '2025-01-02T00:00:00.000Z'
                )
                """
            )
            assert maybe_enqueue_face_cluster(wconn) is None
    finally:
        db.close()


def test_cluster_renumbering_race_fallback_for_name_assign_and_ignore(tmp_path: Path) -> None:
    """Naming, assigning, or ignoring a stale/renumbered cluster resolves seamlessly via sample_face_ids."""
    db, cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )

            def _make_cluster(prefix: str, count: int, seed_base: int) -> tuple[int, list[int]]:
                base = _unit_vec(seed_base)
                fids: list[int] = []
                for idx in range(count):
                    aid = _insert_asset(wconn, lib.id, f"{prefix}_{idx}.jpg")
                    fids.append(_insert_face(wconn, aid, _unit_vec(seed_base * 10 + idx, 0.02, base)))
                cid = int(
                    wconn.execute(
                        """
                        INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                        VALUES ('chinese_whispers', ?, ?, 'unreviewed')
                        RETURNING id
                        """,
                        (fids[0], len(fids)),
                    ).fetchone()["id"]
                )
                ph = ",".join("?" for _ in fids)
                wconn.execute(
                    f"UPDATE face_detections SET cluster_id = ? WHERE id IN ({ph})",
                    [cid, *fids],
                )
                return cid, fids

            # Cluster 1: renumbered before user clicks Name ("Luke Evankovich")
            old_c1, c1_fids = _make_cluster("luke", 4, 101)
            extra_luke_aid = _insert_asset(wconn, lib.id, "luke_extra.jpg")
            extra_luke_fid = _insert_face(wconn, extra_luke_aid, _unit_vec(1019, 0.02, _unit_vec(101)))
            new_c1 = int(
                wconn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                    VALUES ('chinese_whispers', ?, 5, 'unreviewed')
                    RETURNING id
                    """,
                    (c1_fids[0],),
                ).fetchone()["id"]
            )
            all_c1_fids = [*c1_fids, extra_luke_fid]
            wconn.execute(
                f"UPDATE face_detections SET cluster_id = ? WHERE id IN ({','.join('?' for _ in all_c1_fids)})",
                [new_c1, *all_c1_fids],
            )
            wconn.execute("DELETE FROM face_clusters WHERE id = ?", (old_c1,))

            # Cluster 2: renumbered before user clicks Assign to existing person
            old_c2, c2_fids = _make_cluster("assign", 3, 202)
            new_c2 = int(
                wconn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                    VALUES ('chinese_whispers', ?, 3, 'unreviewed')
                    RETURNING id
                    """,
                    (c2_fids[0],),
                ).fetchone()["id"]
            )
            wconn.execute(
                f"UPDATE face_detections SET cluster_id = ? WHERE id IN ({','.join('?' for _ in c2_fids)})",
                [new_c2, *c2_fids],
            )
            wconn.execute("DELETE FROM face_clusters WHERE id = ?", (old_c2,))

            # Cluster 3: renumbered before user clicks Ignore
            old_c3, c3_fids = _make_cluster("ign", 3, 303)
            new_c3 = int(
                wconn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                    VALUES ('chinese_whispers', ?, 3, 'unreviewed')
                    RETURNING id
                    """,
                    (c3_fids[0],),
                ).fetchone()["id"]
            )
            wconn.execute(
                f"UPDATE face_detections SET cluster_id = ? WHERE id IN ({','.join('?' for _ in c3_fids)})",
                [new_c3, *c3_fids],
            )
            wconn.execute("DELETE FROM face_clusters WHERE id = ?", (old_c3,))

            # Cluster 4: deleted and faces momentarily unclustered (cluster_id IS NULL)
            old_c4, c4_fids = _make_cluster("direct", 2, 404)
            wconn.execute(
                f"UPDATE face_detections SET cluster_id = NULL WHERE id IN ({','.join('?' for _ in c4_fids)})",
                c4_fids,
            )
            wconn.execute("DELETE FROM face_clusters WHERE id = ?", (old_c4,))

        app = create_app(config=cfg, db=db, enable_theme_watcher=False, probe_llama_in_status=False)
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # A. Name stale old_c1 using sample_face_ids -> resolves to new_c1 with all 5 faces!
            r1 = client.post(
                f"/api/people/clusters/{old_c1}/name",
                json={"name": "Luke Evankovich", "sample_face_ids": c1_fids[:3]},
                headers=headers,
            )
            assert r1.status_code == 200
            b1 = r1.json()
            assert b1["cluster_id"] == old_c1
            assert b1["resolved_cluster_id"] == new_c1
            assert b1["person"]["name"] == "Luke Evankovich"
            assert b1["person"]["face_count"] == 5
            luke_pid = int(b1["person"]["id"])

            # Undo works cleanly on the resolved cluster!
            u1 = client.post(
                "/api/people/undo",
                json={"batch_uuid": b1["batch_uuid"]},
                headers=headers,
            )
            assert u1.status_code == 200
            assert u1.json()["affected_faces"] == 5

            # Re-name again so Luke exists for Assign test
            r1b = client.post(
                f"/api/people/clusters/{old_c1}/name",
                json={"name": "Luke Evankovich", "sample_face_ids": c1_fids[:3]},
                headers=headers,
            )
            assert r1b.status_code == 200
            luke_pid = int(r1b.json()["person"]["id"])

            # B. Assign stale old_c2 to Luke via sample_face_ids -> resolves to new_c2
            r2 = client.post(
                f"/api/people/clusters/{old_c2}/name",
                json={"person_id": luke_pid, "sample_face_ids": c2_fids[:2]},
                headers=headers,
            )
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["resolved_cluster_id"] == new_c2
            assert b2["person"]["face_count"] == 8

            # C. Ignore stale old_c3 via sample_face_ids -> resolves to new_c3
            r3 = client.post(
                f"/api/people/clusters/{old_c3}/ignore",
                json={"sample_face_ids": c3_fids[:2]},
                headers=headers,
            )
            assert r3.status_code == 200
            assert r3.json()["resolved_cluster_id"] == new_c3

            # D. Name stale old_c4 when faces currently have cluster_id IS NULL -> operates directly on faces
            r4 = client.post(
                f"/api/people/clusters/{old_c4}/name",
                json={"name": "Direct Match", "sample_face_ids": c4_fids},
                headers=headers,
            )
            assert r4.status_code == 200
            b4 = r4.json()
            assert b4["resolved_cluster_id"] is None
            assert b4["person"]["name"] == "Direct Match"
            assert b4["person"]["face_count"] == 2

            # Undo direct-face naming restores faces cleanly
            u4 = client.post(
                "/api/people/undo",
                json={"batch_uuid": b4["batch_uuid"]},
                headers=headers,
            )
            assert u4.status_code == 200
            assert u4.json()["affected_faces"] == 2

            # E. Calling Name on already-named sample faces returns clean plain-English 409
            r_dup = client.post(
                f"/api/people/clusters/{old_c1}/name",
                json={"name": "Duplicate Luke", "sample_face_ids": c1_fids},
                headers=headers,
            )
            assert r_dup.status_code == 409
            assert "already named or matched" in r_dup.json()["detail"].lower()
            assert str(old_c1) not in r_dup.json()["detail"]

            # F. Calling Name on nonexistent cluster with no sample_face_ids returns plain-English 404
            r_gone = client.post(
                "/api/people/clusters/999999/name",
                json={"name": "Ghost"},
                headers=headers,
            )
            assert r_gone.status_code == 404
            assert "999999" not in r_gone.json()["detail"]
            assert "no longer available" in r_gone.json()["detail"].lower()
    finally:
        db.close()


def test_run_face_clustering_preserves_stable_cluster_ids_and_emits_sse(tmp_path: Path) -> None:
    """Re-clustering preserves existing face_clusters.id for overlapping groups and emits people_updated."""
    db, cfg = _make_env(tmp_path)
    try:
        base_a = _unit_vec(11)
        base_b = _unit_vec(22)
        base_c = _unit_vec(33)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            fids_a = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"a_{i}.jpg"),
                    _unit_vec(1100 + i, 0.02, base_a),
                    quality=0.95 - i * 0.02,
                )
                for i in range(4)
            ]
            fids_b = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"b_{i}.jpg"),
                    _unit_vec(2200 + i, 0.02, base_b),
                    quality=0.92 - i * 0.02,
                )
                for i in range(3)
            ]

        events: list[tuple[str, dict[str, Any]]] = []

        class _StubHub:
            def publish(self, event: str, payload: dict[str, Any]) -> None:
                events.append((event, payload))

        res1 = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42, event_hub=_StubHub())
        assert res1["clusters_created"] == 2
        assert len(events) == 1
        assert events[0][0] == "people_updated"
        assert events[0][1]["action"] == "face_cluster"

        with db.read_conn() as rconn:
            cid_a_1 = int(
                rconn.execute("SELECT cluster_id FROM face_detections WHERE id = ?", (fids_a[0],)).fetchone()[
                    "cluster_id"
                ]
            )
            cid_b_1 = int(
                rconn.execute("SELECT cluster_id FROM face_detections WHERE id = ?", (fids_b[0],)).fetchone()[
                    "cluster_id"
                ]
            )
            rev1 = rconn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (faces_handler.FACE_CLUSTER_REVISION_KEY,),
            ).fetchone()["value_json"]
            assert int(rev1) == 1

        # Add more faces to A, B, and a brand new person C
        with db.write_tx() as wconn:
            for i in range(4, 6):
                fids_a.append(
                    _insert_face(
                        wconn,
                        _insert_asset(wconn, lib.id, f"a_{i}.jpg"),
                        _unit_vec(1100 + i, 0.02, base_a),
                    )
                )
            fids_b.append(
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, "b_3.jpg"),
                    _unit_vec(2203, 0.02, base_b),
                )
            )
            fids_c = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"c_{i}.jpg"),
                    _unit_vec(3300 + i, 0.02, base_c),
                )
                for i in range(3)
            ]

        res2 = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42, event_hub=_StubHub())
        assert res2["clusters_created"] == 3
        assert len(events) == 2

        with db.read_conn() as rconn:
            cid_a_2 = int(
                rconn.execute("SELECT cluster_id FROM face_detections WHERE id = ?", (fids_a[0],)).fetchone()[
                    "cluster_id"
                ]
            )
            cid_b_2 = int(
                rconn.execute("SELECT cluster_id FROM face_detections WHERE id = ?", (fids_b[0],)).fetchone()[
                    "cluster_id"
                ]
            )
            cid_c_2 = int(
                rconn.execute("SELECT cluster_id FROM face_detections WHERE id = ?", (fids_c[0],)).fetchone()[
                    "cluster_id"
                ]
            )
            # A and B kept their exact original cluster IDs!
            assert cid_a_2 == cid_a_1
            assert cid_b_2 == cid_b_1
            assert cid_c_2 not in (cid_a_1, cid_b_1)

            row_a = rconn.execute("SELECT face_count FROM face_clusters WHERE id = ?", (cid_a_2,)).fetchone()
            assert int(row_a["face_count"]) == 6
            rev2 = rconn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (faces_handler.FACE_CLUSTER_REVISION_KEY,),
            ).fetchone()["value_json"]
            assert int(rev2) == 2

        # Verify sync POST /api/people/recluster?sync=true also publishes people_updated
        app = create_app(config=cfg, db=db, enable_theme_watcher=False, probe_llama_in_status=False)
        api_events: list[tuple[str, dict[str, Any]]] = []
        real_pub = app.state.event_hub.publish

        def _cap(ev: str, payload: dict[str, Any]) -> None:
            api_events.append((ev, payload))
            real_pub(ev, payload)

        app.state.event_hub.publish = _cap  # type: ignore[method-assign]
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            resp = client.post("/api/people/recluster?sync=true", headers={CSRF_HEADER: csrf})
            assert resp.status_code == 200
            assert any(ev == "people_updated" and p.get("action") == "face_cluster" for ev, p in api_events)
    finally:
        db.close()


def test_face_cluster_debounce_during_bulk_backlog_and_manual_override(tmp_path: Path) -> None:
    """Incremental face_cluster is debounced during bulk face_detect backlogs, while manual/tail runs immediately."""
    db, cfg = _make_env(tmp_path)
    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn,
                LibraryCreate(name="Main", root_path=str(tmp_path / "photos")),
            )
            # Queue 5 face_detect jobs (active bulk scan)
            for i in range(5):
                aid = _insert_asset(wconn, lib.id, f"bk_{i}.jpg")
                jobs_q.enqueue_job(
                    wconn,
                    lane="face_cpu",
                    job_type="face_detect",
                    dedupe_key=f"face_detect:{aid}",
                    priority=150,
                    asset_id=aid,
                )
            # Seed an existing cluster + 250 new unassigned faces
            first_aid = _insert_asset(wconn, lib.id, "seed.jpg")
            first_fid = _insert_face(wconn, first_aid, _unit_vec(1))
            wconn.execute(
                """
                INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                VALUES ('chinese_whispers', ?, 1, 'unreviewed')
                """,
                (first_fid,),
            )
            for i in range(250):
                aid = _insert_asset(wconn, lib.id, f"inc_{i}.jpg")
                _insert_face(wconn, aid, _unit_vec(500 + i))

            t0 = 1_700_000_000_000
            enq = maybe_enqueue_face_cluster(wconn, now_ms=t0)
            assert enq is not None
            jid, created = enq
            assert created is True
            row = wconn.execute("SELECT priority, run_after FROM jobs WHERE id = ?", (jid,)).fetchone()
            assert int(row["priority"]) == FACE_CLUSTER_PRIORITY
            assert int(row["run_after"]) == t0 + faces_handler.FACE_CLUSTER_DEBOUNCE_MS

            # Subsequent call 10s later does NOT push run_after further out
            enq2 = maybe_enqueue_face_cluster(wconn, now_ms=t0 + 10_000)
            assert enq2 == (jid, False)
            row2 = wconn.execute("SELECT run_after FROM jobs WHERE id = ?", (jid,)).fetchone()
            assert int(row2["run_after"]) == t0 + faces_handler.FACE_CLUSTER_DEBOUNCE_MS

        # Manual "Group Faces" button immediately overrides run_after=0 and priority=50
        app = create_app(config=cfg, db=db, enable_theme_watcher=False, probe_llama_in_status=False)
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            resp = client.post("/api/people/recluster", headers={CSRF_HEADER: csrf})
            assert resp.status_code == 200
            assert resp.json()["job_id"] == jid

        with db.read_conn() as rconn:
            row3 = rconn.execute("SELECT priority, run_after FROM jobs WHERE id = ?", (jid,)).fetchone()
            assert int(row3["priority"]) == 50
            assert int(row3["run_after"]) == 0
    finally:
        db.close()
