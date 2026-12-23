"""Regression tests for expired cloud approval reaping, duplicate-spend prevention & consumed race."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as lib_q
from mirrormere.models import CloudApproveRequest, LibraryCreate
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    execute_cloud_job,
)
from mirrormere.worker.handlers.vlm_local import process_vlm_tag
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import WorkerSupervisor


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )
    cfg.ensure_directories()
    return cfg


def _make_jpeg(path: Path, color: tuple[int, int, int] = (90, 140, 190)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), color)
    img.save(path, format="JPEG", quality=90)


def _seed_assets(db: Database, photos_dir: Path, count: int) -> list[int]:
    with db.write_tx() as conn:
        lib = lib_q.create_library(
            conn, LibraryCreate(name="Test Library", root_path=str(photos_dir))
        )
        asset_ids: list[int] = []
        for idx in range(count):
            fname = f"photo_{idx + 1}.jpg"
            fpath = photos_dir / fname
            _make_jpeg(fpath, color=(40 + idx * 30, 100, 160))
            st = fpath.stat()
            row = conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type,
                    file_size, mtime_ns, width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    has_gps, status
                )
                VALUES (
                    ?, ?, '', ?, ?, '.jpg',
                    'photo', 'image/jpeg',
                    ?, ?, 640, 480, 1.3333,
                    ?, 2025, 6, ?,
                    0, 'active'
                )
                RETURNING id
                """,
                (
                    lib.id,
                    fname,
                    fname,
                    Path(fname).stem,
                    st.st_size,
                    st.st_mtime_ns,
                    f"2025-06-{idx + 1:02d}T12:00:00.000Z",
                    idx + 1,
                ),
            ).fetchone()
            asset_ids.append(int(row["id"]))
        return asset_ids


class _RecordingCloudTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.calls.append({"model_id": model_id, "images": len(images)})
        return CloudJsonResponse(
            data={
                "scene_summary": "A sunny park scene",
                "tags": ["park", "sunny"],
                "subjects": ["trees"],
                "setting": "outdoor",
                "lighting": "daylight",
                "mood": ["calm"],
                "dominant_colors": ["green"],
                "ocr_text": "",
                "inferred_location": None,
                "quality": {
                    "sharpness": "sharp",
                    "exposure": "balanced",
                    "framing": "strong",
                    "is_screenshot_or_doc": False,
                    "aesthetic_tier": "good",
                },
            },
            input_tokens=1100,
            output_tokens=250,
            http_status=200,
        )

    def generate_image_cleanup(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
        raise NotImplementedError

    def generate_image_synthesis(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
        raise NotImplementedError

    def list_models(self) -> list[dict[str, Any]]:
        return []

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


def _make_mock_llama_client() -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "qwen/qwen3.5-4b",
                            "status": {"value": "loaded"},
                            "capabilities": ["vision"],
                        }
                    ]
                },
            )
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=[{"id": 0, "is_processing": False}])
        if request.url.path.endswith("/v1/chat/completions"):
            payload = {
                "scene_summary": "Local AI description of a bright garden",
                "tags": ["garden", "flowers"],
                "subjects": ["flowers"],
                "setting": "outdoor",
                "lighting": "daylight",
                "mood": ["cheerful"],
                "dominant_colors": ["green"],
                "ocr_text": "",
                "inferred_location": None,
                "quality": {
                    "sharpness": "sharp",
                    "exposure": "balanced",
                    "framing": "strong",
                    "is_screenshot_or_doc": False,
                    "aesthetic_tier": "good",
                },
            }
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 180},
                },
            )
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_reap_expired_cloud_approvals_and_pipeline_status_separation(tmp_path: Path) -> None:
    """Expired cloud approvals show under expired_queued (not runnable queued) and are reaped cleanly."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        asset_ids = _seed_assets(db, tmp_path / "photos", 3)
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyExpiredReapTestKey000000000001",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=asset_ids,
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            # Backdate expiry so approval is already expired
            expired_ts = (datetime.now(UTC) - timedelta(hours=2)).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3] + "Z"
            conn.execute(
                "UPDATE ai_approvals SET expires_at = ? WHERE id = ?",
                (expired_ts, ap.approval_id),
            )

        # Before reaping: get_pipeline_status separates expired_queued from runnable queued
        with db.read_conn() as rconn:
            status_before = jobs_q.get_pipeline_status(rconn)
        cloud_lane = next(lane for lane in status_before.lanes if lane.lane == "cloud_optin")
        assert cloud_lane.queued == 0
        assert cloud_lane.expired_queued == 3
        assert status_before.counts.queued == 0

        # Supervisor reaper flips approval -> expired and cancels stale queued cloud_optin jobs
        sup = WorkerSupervisor(db, cfg, enable_watchers=False, apply_nice=False)
        sup._reap_once()

        with db.read_conn() as rconn:
            ap_row = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap.approval_id,)
            ).fetchone()
            assert ap_row is not None and ap_row["status"] == "expired"

            job_rows = rconn.execute(
                "SELECT status, error_code FROM jobs WHERE approval_id = ?",
                (ap.approval_id,),
            ).fetchall()
            assert len(job_rows) == 3
            assert all(r["status"] == "cancelled" for r in job_rows)
            assert all(r["error_code"] == "APPROVAL_EXPIRED" for r in job_rows)

            status_after = jobs_q.get_pipeline_status(rconn)
        cloud_after = next(lane for lane in status_after.lanes if lane.lane == "cloud_optin")
        assert cloud_after.queued == 0
        assert cloud_after.expired_queued == 0
    finally:
        db.close()


def test_local_vlm_supersedes_queued_cloud_tag_and_prevents_duplicate_spend(
    tmp_path: Path,
) -> None:
    """Local VLM cancels queued cloud_vlm_tag; cloud_vlm_tag also skips already-tagged assets at $0."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        asset_ids = _seed_assets(db, tmp_path / "photos", 3)
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyDedupSpendTestKey0000000000002",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        # 1. Enqueue cloud_vlm_tag batch #1 for all 3 photos
        with db.write_tx() as conn:
            ap1 = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=asset_ids,
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )

        # 2. Local VLM tags photo 0 -> MUST cancel photo 0's queued cloud_vlm_tag job
        with _make_mock_llama_client() as mock_llama:
            ann_id = process_vlm_tag(db, cfg, asset_ids[0], http_client=mock_llama)
            assert ann_id > 0

        with db.read_conn() as rconn:
            j0 = rconn.execute(
                "SELECT status, error_code FROM jobs WHERE approval_id = ? AND asset_id = ?",
                (ap1.approval_id, asset_ids[0]),
            ).fetchone()
            assert j0["status"] == "cancelled"
            assert j0["error_code"] == "SUPERSEDED_BY_LOCAL_VLM"

            j1 = rconn.execute(
                "SELECT status FROM jobs WHERE approval_id = ? AND asset_id = ?",
                (ap1.approval_id, asset_ids[1]),
            ).fetchone()
            assert j1["status"] == "queued"

        # 3. Enqueue a newer cloud_vlm_tag batch #2 overlapping photo 1 & 2 -> cancels batch #1 jobs!
        with db.write_tx() as conn:
            ap2 = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=[asset_ids[1], asset_ids[2]],
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )

        with db.read_conn() as rconn:
            for aid in (asset_ids[1], asset_ids[2]):
                old_j = rconn.execute(
                    "SELECT status, error_code FROM jobs WHERE approval_id = ? AND asset_id = ?",
                    (ap1.approval_id, aid),
                ).fetchone()
                assert old_j["status"] == "cancelled"
                assert old_j["error_code"] == "SUPERSEDED_BY_NEWER_BATCH"

                new_j = rconn.execute(
                    "SELECT status FROM jobs WHERE approval_id = ? AND asset_id = ?",
                    (ap2.approval_id, aid),
                ).fetchone()
                assert new_j["status"] == "queued"

        # 4. Simulate photo 1 getting an active VLM annotation while still queued in batch #2
        #    (e.g., race with local VLM or another batch) -> cloud_vlm_tag MUST skip it at $0.00!
        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
                VALUES ('gemini', 'gemini-3.8-flash', 'vlm_tag', 'v1', 'v1')
                ON CONFLICT DO NOTHING
                """
            )
            mc_id = int(
                conn.execute(
                    "SELECT id FROM ai_model_configs WHERE provider = 'gemini' AND model_id = 'gemini-3.8-flash'"
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO vlm_annotations (
                    asset_id, model_config_id, is_active, scene_summary,
                    tags_json, subjects_json, objects_json, mood_json, dominant_colors_json,
                    raw_response_json
                )
                VALUES (?, ?, 1, 'Already tagged', '["existing"]', '[]', '[]', '[]', '[]', '{}')
                """,
                (asset_ids[1], mc_id),
            )

        transport = _RecordingCloudTransport()
        processed = run_worker_once(
            db, cfg, lanes=("cloud_optin",), max_jobs=10, cloud_transport=transport
        )
        assert processed == 2
        # Only photo 2 should have triggered a cloud API call; photo 1 was skipped at $0.00!
        assert len(transport.calls) == 1

        with db.read_conn() as rconn:
            ledger_rows = rconn.execute(
                "SELECT asset_id, status, estimated_cost_usd FROM ai_usage_ledger ORDER BY id ASC"
            ).fetchall()
            assert len(ledger_rows) == 1
            assert int(ledger_rows[0]["asset_id"]) == asset_ids[2]
            assert ledger_rows[0]["status"] == "succeeded"

            ap2_row = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap2.approval_id,)
            ).fetchone()
            assert ap2_row["status"] == "consumed"
    finally:
        db.close()


def test_concurrent_final_jobs_mark_bulk_approval_consumed(tmp_path: Path) -> None:
    """Two workers finishing the final 2 jobs of a batch simultaneously still mark approval consumed."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        asset_ids = _seed_assets(db, tmp_path / "photos", 2)
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyConcurrentRaceKey0000000000003",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=asset_ids,
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )

        # Both workers lease the final 2 jobs concurrently
        with db.write_tx() as conn:
            job1 = jobs_q.claim_job(conn, lane="cloud_optin", worker_id="w-1")
            job2 = jobs_q.claim_job(conn, lane="cloud_optin", worker_id="w-2")
        assert job1 is not None and job2 is not None

        # Both finish execute_cloud_job() BEFORE either calls complete_job() (the exact 1ms race!)
        transport = _RecordingCloudTransport()
        for job in (job1, job2):
            execute_cloud_job(
                db,
                cfg,
                job_id=int(job["id"]),
                job_type=str(job["job_type"]),
                approval_id=int(job["approval_id"]),
                payload=json.loads(str(job["payload_json"])),
                transport=transport,
                use_keyring=False,
            )

        # Confirm both were still leased during execute_cloud_job so approval remained 'approved'
        with db.read_conn() as rconn:
            mid = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap.approval_id,)
            ).fetchone()
            assert mid["status"] == "approved"

        # Now both workers concurrently invoke complete_job() through a barrier
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def _finish(jid: int, wid: str) -> None:
            try:
                barrier.wait(timeout=5.0)
                with db.write_tx() as wconn:
                    ok = jobs_q.complete_job(wconn, job_id=jid, worker_id=wid)
                    assert ok
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_finish, args=(int(job1["id"]), "w-1"))
        t2 = threading.Thread(target=_finish, args=(int(job2["id"]), "w-2"))
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert not errors

        with db.read_conn() as rconn:
            final_ap = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap.approval_id,)
            ).fetchone()
            assert final_ap is not None and final_ap["status"] == "consumed"
    finally:
        db.close()


def test_pipeline_status_dedupes_vlm_local_queued_covered_by_cloud_vlm_tag(
    tmp_path: Path,
) -> None:
    """Overlapping queued vlm_tag + queued/active cloud_vlm_tag are not double-counted."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        asset_ids = _seed_assets(db, tmp_path / "photos", 5)
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyDedupeQueuedTestKey00000000004",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            # Queue local vlm_tag for all 5 assets + 1 unrelated thumb job
            for aid in asset_ids:
                jobs_q.enqueue_job(
                    conn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_tag:{aid}:v1",
                    asset_id=aid,
                    payload={"asset_id": aid},
                )
            jobs_q.enqueue_job(
                conn,
                lane="thumbs",
                job_type="thumb_gen",
                dedupe_key=f"thumb_gen:{asset_ids[0]}",
                asset_id=asset_ids[0],
                payload={"asset_id": asset_ids[0]},
            )
            # Queue cloud_vlm_tag for assets 0, 1, 2 (leaving assets 3 & 4 local-only)
            ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=asset_ids[:3],
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            # Lease one cloud_vlm_tag job so we verify both queued AND leased/running coverage
            leased = jobs_q.claim_job(conn, lane="cloud_optin", worker_id="cloud-w1")
            assert leased is not None

        with db.read_conn() as rconn:
            st = jobs_q.get_pipeline_status(rconn)

        vlm_lane = next(lane for lane in st.lanes if lane.lane == "vlm_local")
        cloud_lane = next(lane for lane in st.lanes if lane.lane == "cloud_optin")
        thumbs_lane = next(lane for lane in st.lanes if lane.lane == "thumbs")

        # 3 of 5 vlm_tag jobs are covered by cloud (2 queued + 1 leased); 2 remain local-only
        assert vlm_lane.cloud_covered_queued == 3
        assert vlm_lane.queued == 2
        assert cloud_lane.queued == 2
        assert cloud_lane.running == 1
        assert thumbs_lane.queued == 1
        # Top-level queued == sum of visible lane queued counts (2 + 2 + 1 = 5), not 8!
        assert st.counts.queued == sum(lane.queued for lane in st.lanes)
        assert st.counts.queued == 5
        assert st.counts.running == 1

        # Expire the cloud approval: expired queued cloud jobs must NOT hide local vlm_tag jobs,
        # while the already-leased cloud job still covers its 1 asset.
        with db.write_tx() as conn:
            expired_ts = (datetime.now(UTC) - timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3] + "Z"
            conn.execute(
                "UPDATE ai_approvals SET expires_at = ? WHERE id = ?",
                (expired_ts, ap.approval_id),
            )

        with db.read_conn() as rconn:
            st_expired = jobs_q.get_pipeline_status(rconn)
        vlm_exp = next(lane for lane in st_expired.lanes if lane.lane == "vlm_local")
        cloud_exp = next(lane for lane in st_expired.lanes if lane.lane == "cloud_optin")
        assert cloud_exp.queued == 0
        assert cloud_exp.expired_queued == 2
        assert cloud_exp.running == 1
        assert vlm_exp.cloud_covered_queued == 1
        assert vlm_exp.queued == 4
        assert st_expired.counts.queued == 5  # 4 vlm_local + 0 cloud + 1 thumbs

        # Cancel all cloud jobs -> all 5 local vlm_tag jobs immediately reappear in vlm_local
        with db.write_tx() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'cancelled' WHERE lane = 'cloud_optin' AND approval_id = ?",
                (ap.approval_id,),
            )

        with db.read_conn() as rconn:
            st_cancelled = jobs_q.get_pipeline_status(rconn)
        vlm_after = next(lane for lane in st_cancelled.lanes if lane.lane == "vlm_local")
        assert vlm_after.cloud_covered_queued == 0
        assert vlm_after.queued == 5
        assert st_cancelled.counts.queued == 6  # 5 vlm_local + 1 thumbs
    finally:
        db.close()


def test_clear_expired_cloud_jobs_api_endpoint(tmp_path: Path) -> None:
    """POST /api/pipeline/cloud/clear-expired expires overdue approvals & cancels stale cloud jobs."""
    from fastapi.testclient import TestClient

    from mirrormere.api.app import create_app
    from mirrormere.api.security import CSRF_HEADER

    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        asset_ids = _seed_assets(db, tmp_path / "photos", 2)
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyClearExpiredApiTestKey0000000003",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=asset_ids,
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            expired_ts = (datetime.now(UTC) - timedelta(hours=3)).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3] + "Z"
            conn.execute(
                "UPDATE ai_approvals SET expires_at = ? WHERE id = ?",
                (expired_ts, ap.approval_id),
            )

        app = create_app(config=cfg, db=db, probe_llama_in_status=False)
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            assert client.post("/api/pipeline/cloud/clear-expired").status_code == 403
            res = client.post("/api/pipeline/cloud/clear-expired", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert data["ok"] is True
            assert data["expired_approvals"] == 1
            assert data["cancelled_jobs"] == 2

            status_after = client.get("/api/pipeline/status").json()
            cloud_lane = next(
                lane for lane in status_after["lanes"] if lane["lane"] == "cloud_optin"
            )
            assert cloud_lane["expired_queued"] == 0
    finally:
        db.close()
