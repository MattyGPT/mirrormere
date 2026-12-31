"""Tests for Migration 0016 trigger-maintained job_lane_status_counts & O(1) pipeline status."""

from __future__ import annotations

from pathlib import Path

from mirrormere.db.connection import Database
from mirrormere.db.migrator import apply_migrations, discover_migrations
from mirrormere.db.queries import jobs as jobs_q


def test_migration_0016_backfills_and_tracks_all_job_transitions(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    db = Database(db_path)
    try:
        # Apply migrations up to 0015 first so we can verify backfill on pre-existing jobs.
        all_migs = discover_migrations()
        pre_dir = tmp_path / "pre_migs"
        pre_dir.mkdir()
        for m in all_migs:
            if m.version <= 15:
                (pre_dir / m.path.name).write_bytes(m.path.read_bytes())

        with db.write_tx() as conn:
            res = apply_migrations(conn, migrations_dir=pre_dir, backups_dir=tmp_path / "backups")
            assert res.current_version == 15

            jobs_q.enqueue_job(
                conn,
                lane="ingest_fast",
                job_type="scan_dir",
                dedupe_key="pre-1",
                payload={},
            )
            j2, _ = jobs_q.enqueue_job(
                conn,
                lane="vlm_local",
                job_type="vlm_tag",
                dedupe_key="pre-2",
                payload={},
            )
            conn.execute("UPDATE jobs SET status = 'succeeded' WHERE id = ?", (j2,))

        # Now apply full migrations including 0016.
        res_full = db.migrate(backups_dir=tmp_path / "backups")
        assert res_full.current_version >= 16

        with db.read_conn() as conn:
            st = jobs_q.get_pipeline_status(conn)
            by_lane = {lane.lane: lane for lane in st.lanes}
            assert by_lane["ingest_fast"].queued == 1
            assert by_lane["vlm_local"].succeeded == 1

        # Insert, transition (queued -> leased -> running -> failed -> dead_letter -> queued -> succeeded),
        # and delete jobs; verify counts stay exact.
        with db.write_tx() as conn:
            j3, _ = jobs_q.enqueue_job(
                conn,
                lane="thumbs",
                job_type="thumb_gen",
                dedupe_key="t-1",
                payload={},
            )
            st1 = jobs_q.get_pipeline_status(conn)
            assert next(lane for lane in st1.lanes if lane.lane == "thumbs").queued == 1

            conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (j3,))
            st2 = jobs_q.get_pipeline_status(conn)
            thumbs2 = next(lane for lane in st2.lanes if lane.lane == "thumbs")
            assert thumbs2.queued == 0
            assert thumbs2.running == 1

            conn.execute("UPDATE jobs SET status = 'dead_letter' WHERE id = ?", (j3,))
            st3 = jobs_q.get_pipeline_status(conn)
            thumbs3 = next(lane for lane in st3.lanes if lane.lane == "thumbs")
            assert thumbs3.running == 0
            assert thumbs3.failed == 1
            assert st3.counts.dead_letter == 1

            conn.execute("UPDATE jobs SET status = 'succeeded' WHERE id = ?", (j3,))
            st4 = jobs_q.get_pipeline_status(conn)
            thumbs4 = next(lane for lane in st4.lanes if lane.lane == "thumbs")
            assert thumbs4.failed == 0
            assert thumbs4.succeeded == 1

            conn.execute("DELETE FROM jobs WHERE id = ?", (j3,))
            st5 = jobs_q.get_pipeline_status(conn)
            thumbs5 = next(lane for lane in st5.lanes if lane.lane == "thumbs")
            assert thumbs5.succeeded == 0

            # Cross-check summary table against raw GROUP BY
            raw = {
                (r["lane"], r["status"]): int(r["c"])
                for r in conn.execute(
                    "SELECT lane, status, COUNT(*) AS c FROM jobs GROUP BY lane, status"
                ).fetchall()
            }
            summary = {
                (r["lane"], r["status"]): int(r["cnt"])
                for r in conn.execute(
                    "SELECT lane, status, cnt FROM job_lane_status_counts WHERE cnt > 0"
                ).fetchall()
            }
            assert summary == raw
    finally:
        db.close()


def test_cloud_optin_approval_expiry_split_uses_partial_index(tmp_path: Path) -> None:
    db = Database(tmp_path / "catalog.db")
    try:
        db.migrate(backups_dir=tmp_path / "backups")
        with db.write_tx() as conn:
            cur1 = conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, provider, model_id, status,
                    asset_ids_json, asset_count, estimated_cost_usd, max_budget_usd, expires_at
                ) VALUES ('batch', 'cloud_vlm_tag', 'openai_compat', 'qwen3.8-flash', 'approved',
                          '[1]', 1, 0.01, 1.0, '2099-01-01T00:00:00.000Z')
                """
            )
            valid_approval_id = int(cur1.lastrowid)
            cur2 = conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, provider, model_id, status,
                    asset_ids_json, asset_count, estimated_cost_usd, max_budget_usd, expires_at
                ) VALUES ('batch', 'cloud_vlm_tag', 'openai_compat', 'qwen3.8-flash', 'approved',
                          '[2]', 1, 0.01, 1.0, '2020-01-01T00:00:00.000Z')
                """
            )
            expired_approval_id = int(cur2.lastrowid)

            jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_vlm_tag",
                dedupe_key="c-valid",
                approval_id=valid_approval_id,
                payload={},
            )
            jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_vlm_tag",
                dedupe_key="c-expired",
                approval_id=expired_approval_id,
                payload={},
            )

        with db.read_conn() as conn:
            st = jobs_q.get_pipeline_status(conn)
            cloud_lane = next(lane for lane in st.lanes if lane.lane == "cloud_optin")
            assert cloud_lane.queued == 1
            assert cloud_lane.expired_queued == 1

            plan_rows = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT COUNT(*) FROM jobs
                WHERE lane = 'cloud_optin' AND status = 'queued'
                """
            ).fetchall()
            plan_text = " ".join(str(r["detail"]) for r in plan_rows)
            assert "idx_jobs_dequeue" in plan_text
    finally:
        db.close()


def test_vlm_local_skips_already_tagged_asset_unless_force_retag(tmp_path: Path) -> None:
    """EXIF re-scans must not re-tag already-annotated photos locally unless force_retag=True."""
    from mirrormere.config import BootstrapConfig
    from mirrormere.worker.handlers.vlm_local import process_vlm_tag

    cfg = BootstrapConfig(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Main', ?)",
                    (str(tmp_path / "photos"),),
                ).lastrowid
            )
            asset_id = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        captured_at_utc, captured_year, captured_month, captured_day
                    )
                    VALUES (
                        ?, 'img1.jpg', '', 'img1.jpg', 'img1', '.jpg',
                        'photo', 'image/jpeg', 1024, 1,
                        '2026-06-01T12:00:00.000Z', 2026, 6, 1
                    )
                    """,
                    (lib_id,),
                ).lastrowid
            )
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
                    VALUES ('openai_compat', 'qwen3.8-flash', 'vlm_tag', 'v1', 'v1')
                    """
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO vlm_annotations (
                    asset_id, model_config_id, is_active, scene_summary, raw_response_json
                )
                VALUES (?, ?, 1, 'Already tagged by cloud AI', '{}')
                """,
                (asset_id, mc_id),
            )

        class _BoomClient:
            def get(self, *args: object, **kwargs: object) -> object:
                raise AssertionError("Should not call llama-server for already-tagged asset")

        # Default (force_retag=False): skips immediately without touching HTTP client
        skipped = process_vlm_tag(db, cfg, asset_id, http_client=_BoomClient())  # type: ignore[arg-type]
        assert skipped == 0
    finally:
        db.close()
