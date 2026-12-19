"""Sprint 2A Wave 1 DB tests: Migration 0007, 512-d visual search & 3-way RRF, Map R-Tree, Blink Culling & OCR."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as collections_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import AssetUpdateRequest, CollectionCreate


def _unit_vec(dim: int, primary_axis: int, secondary_axis: int | None = None, secondary_weight: float = 0.0) -> bytes:
    vec = np.zeros(dim, dtype=np.float32)
    vec[primary_axis % dim] = 1.0
    if secondary_axis is not None and secondary_weight != 0.0:
        vec[secondary_axis % dim] += float(secondary_weight)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec.tobytes()


def _insert_photo_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    captured_at: str = "2026-06-15T12:00:00.000Z",
    year: int = 2026,
    month: int = 6,
    day: int = 15,
    rating: int = 0,
    media_type: str = "photo",
    status: str = "active",
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    row = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, status, user_caption
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'image/jpeg', 250000, 1750000000000000000,
                2400, 1600, 1.5, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            lib_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext.lower(),
            media_type,
            captured_at,
            year,
            month,
            day,
            rating,
            status,
            user_caption,
        ),
    ).fetchone()
    return int(row["id"])


def test_migration_0007_upgrade_from_0006(tmp_path: Path) -> None:
    """Upgrade 0006 -> 0007 with VACUUM INTO backup, preserving rows/triggers and backfilling rtree_asset_gps."""
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migs"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    for name in (
        "0001_initial_schema.sql",
        "0002_milestone2_search_org.sql",
        "0003_milestone3_faces.sql",
        "0004_milestone4_edits_cloud.sql",
        "0005_milestone5_books_ops.sql",
        "0006_best_take_synthesis.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3, 4, 5, 6]
        assert r1.current_version == 6
        assert r1.backup_path is None

        conn.execute("BEGIN IMMEDIATE")
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('Lib', '/tmp/s2a_lib') RETURNING id"
            ).fetchone()["id"]
        )
        aid_gps = _insert_photo_asset(conn, lib_id, rel_path="2026/paris.jpg")
        aid_gps_del = _insert_photo_asset(conn, lib_id, rel_path="2026/lyon_temp.jpg")
        aid_nogps = _insert_photo_asset(conn, lib_id, rel_path="2026/studio.jpg")

        conn.execute(
            """
            INSERT INTO asset_metadata (asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version)
            VALUES (?, 48.8566, 2.3522, '{}', 'test-v1')
            """,
            (aid_gps,),
        )
        conn.execute(
            """
            INSERT INTO asset_metadata (asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version)
            VALUES (?, 45.7640, 4.8357, '{}', 'test-v1')
            """,
            (aid_gps_del,),
        )
        conn.execute(
            """
            INSERT INTO asset_metadata (asset_id, gps_lat, gps_lon, raw_exif_json, extractor_version)
            VALUES (?, NULL, NULL, '{}', 'test-v1')
            """,
            (aid_nogps,),
        )

        # Customize an existing lane and insert an existing job + ledger row to verify preservation
        conn.execute("UPDATE pipeline_lanes SET concurrency_limit = 7 WHERE lane = 'thumbs'")
        pre_job_id = int(
            conn.execute(
                """
                INSERT INTO jobs (lane, job_type, asset_id, dedupe_key, status)
                VALUES ('thumbs', 'thumb_gen', ?, 'thumb:pre_v7', 'succeeded')
                RETURNING id
                """,
                (aid_gps,),
            ).fetchone()["id"]
        )
        ap_id = int(
            conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, model_id, asset_count,
                    asset_ids_json, estimated_cost_usd, max_budget_usd, status
                )
                VALUES ('asset', 'cloud_edit_propose', 'gemini-4-neon', 1, ?, 0.01, 0.05, 'consumed')
                RETURNING id
                """,
                (f"[{aid_gps}]",),
            ).fetchone()["id"]
        )
        ledger_id = int(
            conn.execute(
                """
                INSERT INTO ai_usage_ledger (
                    approval_id, asset_id, provider, model_id, operation_type,
                    estimated_cost_usd, status
                )
                VALUES (?, ?, 'gemini', 'gemini-4-neon', 'cloud_edit_propose', 0.01, 'succeeded')
                RETURNING id
                """,
                (ap_id, aid_gps),
            ).fetchone()["id"]
        )
        conn.execute("COMMIT")

        # Upgrade 0006 -> 0007
        (migs_dir / "0007_sprint2a_visual_cull_map_ocr.sql").write_text(
            (real_migs / "0007_sprint2a_visual_cull_map_ocr.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [7]
        assert r2.current_version == 7
        assert r2.backup_path is not None and r2.backup_path.is_file()

        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # Pre-existing rows & customizations survived
        assert (
            conn.execute(
                "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'thumbs'"
            ).fetchone()["concurrency_limit"]
            == 7
        )
        assert conn.execute("SELECT id FROM jobs WHERE id = ?", (pre_job_id,)).fetchone() is not None

        # Append-only triggers on ai_usage_ledger are still active
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE ai_usage_ledger SET status = 'failed' WHERE id = ?", (ledger_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

        # R-Tree backfilled geotagged assets and skipped non-GPS asset
        rtree_rows = conn.execute(
            "SELECT asset_id, min_lat, min_lon FROM rtree_asset_gps ORDER BY asset_id ASC"
        ).fetchall()
        assert len(rtree_rows) == 2
        assert int(rtree_rows[0]["asset_id"]) == aid_gps
        assert pytest.approx(float(rtree_rows[0]["min_lat"]), abs=1e-4) == 48.8566
        assert pytest.approx(float(rtree_rows[0]["min_lon"]), abs=1e-4) == 2.3522
        assert int(rtree_rows[1]["asset_id"]) == aid_gps_del

        # New lanes & job types work
        lanes = {
            r["lane"]: int(r["lane_order"])
            for r in conn.execute("SELECT lane, lane_order FROM pipeline_lanes").fetchall()
        }
        assert lanes["visual_embed_cpu"] == 25
        assert lanes["ocr_cpu"] == 45
        assert len(lanes) == 8

        j_vis, created_vis = jobs_q.enqueue_job(
            conn,
            lane="visual_embed_cpu",
            job_type="visual_embed",
            asset_id=aid_gps,
            dedupe_key=f"visual_embed:{aid_gps}",
        )
        j_ocr, created_ocr = jobs_q.enqueue_job(
            conn,
            lane="ocr_cpu",
            job_type="ocr_extract",
            asset_id=aid_gps,
            dedupe_key=f"ocr_extract:{aid_gps}",
        )
        assert created_vis and created_ocr and j_vis > 0 and j_ocr > 0

        # Cloud approval guardrail & invalid job_type CHECK still enforced
        with pytest.raises(sqlite3.IntegrityError):
            jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_edit_propose",
                asset_id=aid_gps,
                dedupe_key="illegal:no_approval",
            )

        # Default Sprint 2A settings seeded
        all_s = settings_q.get_all_settings(conn)
        assert all_s["visual_embed_model"] == "Qdrant/clip-ViT-B-32-vision"
        assert all_s["visual_text_model"] == "Qdrant/clip-ViT-B-32-text"
        assert all_s["ocr_enabled"] == "true"
        assert all_s["map_online_tiles"] == "false"

        # Deleting a non-ledger asset cleans up rtree_asset_gps via trigger
        conn.execute("DELETE FROM assets WHERE id = ?", (aid_gps_del,))
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM rtree_asset_gps WHERE asset_id = ?", (aid_gps_del,)
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM rtree_asset_gps").fetchone()[0] == 1

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 7
    finally:
        conn.close()


def test_visual_embeddings_similar_search_and_blas_cache(tmp_path: Path) -> None:
    """Verify upsert_image_embedding, find_visually_similar (incl. exclude_same_day), and BLAS cache."""
    visual_q.clear_visual_vector_cache()
    db = Database(tmp_path / "visual.db")
    try:
        res = db.migrate()
        assert res.current_version >= 7

        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('L1', '/tmp/vlib1') RETURNING id"
                ).fetchone()["id"]
            )
            a_src = _insert_photo_asset(
                conn, lib_id, rel_path="2025/day1_src.jpg", captured_at="2025-07-10T10:00:00Z", year=2025, month=7, day=10
            )
            a_same_day = _insert_photo_asset(
                conn, lib_id, rel_path="2025/day1_near.jpg", captured_at="2025-07-10T10:05:00Z", year=2025, month=7, day=10
            )
            a_other_day = _insert_photo_asset(
                conn, lib_id, rel_path="2024/day2_match.jpg", captured_at="2024-08-20T14:00:00Z", year=2024, month=8, day=20
            )
            a_unrelated = _insert_photo_asset(
                conn, lib_id, rel_path="2023/other.jpg", captured_at="2023-03-01T08:00:00Z", year=2023, month=3, day=1
            )

            # Axis 0 = sunset beach; a_same_day closest, a_other_day second closest, a_unrelated orthogonal
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_src,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0),
                captured_year=2025,
                library_id=lib_id,
                aesthetic_score=8.7,
                clutter_score=0.08,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_same_day,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=1, secondary_weight=0.1),
                captured_year=2025,
                library_id=lib_id,
                aesthetic_score=8.4,
                clutter_score=0.1,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_other_day,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=2, secondary_weight=0.35),
                captured_year=2024,
                library_id=lib_id,
                aesthetic_score=9.1,
                clutter_score=0.05,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_unrelated,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 7),
                captured_year=2023,
                library_id=lib_id,
                aesthetic_score=3.2,
                clutter_score=0.89,
                is_clutter_candidate=True,
            )

        with db.read_conn() as conn:
            # Verify vec0 path
            sim_all = visual_q.find_visually_similar(conn, a_src, limit=10, exclude_same_day=False)
            assert sim_all.source_asset_id == a_src
            assert [it.id for it in sim_all.items] == [a_same_day, a_other_day, a_unrelated]
            assert sim_all.items[0].similarity > sim_all.items[1].similarity > sim_all.items[2].similarity
            assert sim_all.items[1].aesthetic_score == pytest.approx(9.1)
            assert sim_all.items[2].is_clutter_candidate is True

            # Verify exclude_same_day=True skips a_same_day
            sim_diff_day = visual_q.find_visually_similar(conn, a_src, limit=10, exclude_same_day=True)
            assert [it.id for it in sim_diff_day.items] == [a_other_day, a_unrelated]

            # Verify BLAS cache path (threshold=2 forces NumPy SGEMV on 4 vectors)
            blas_hits = visual_q.search_visual_embeddings(
                conn,
                _unit_vec(512, 0),
                top_k=10,
                year_min=2024,
                year_max=2025,
                blas_threshold=2,
            )
            assert [aid for aid, _ in blas_hits] == [a_src, a_same_day, a_other_day]
            assert blas_hits[0][1] == pytest.approx(1.0, abs=1e-4)

            sim_blas = visual_q.find_visually_similar(
                conn, a_src, limit=5, exclude_same_day=True, blas_threshold=2
            )
            assert [it.id for it in sim_blas.items] == [a_other_day, a_unrelated]

        # Verify cache auto-invalidates on new upsert
        with db.write_tx() as conn:
            a_new_best = _insert_photo_asset(
                conn, lib_id, rel_path="2024/new_twin.jpg", captured_at="2024-09-01T12:00:00Z", year=2024, month=9, day=1
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_new_best,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=3, secondary_weight=0.02),
                captured_year=2024,
                library_id=lib_id,
                aesthetic_score=9.5,
            )

        with db.read_conn() as conn:
            sim_after = visual_q.find_visually_similar(
                conn, a_src, limit=5, exclude_same_day=True, blas_threshold=2
            )
            assert sim_after.items[0].id == a_new_best
    finally:
        visual_q.clear_visual_vector_cache()
        db.close()


def test_three_way_rrf_and_sprint2a_filters(tmp_path: Path) -> None:
    """Verify 3-way RRF (FTS5 + bge-small + CLIP visual) and min_aesthetic/exclude_blinks/exclude_clutter/bbox."""
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()
    db = Database(tmp_path / "rrf3.db")
    try:
        db.migrate()
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Main', '/tmp/rrf_lib') RETURNING id"
                ).fetchone()["id"]
            )
            # a_triple: matches FTS5 ("golden sunset"), bge-small text vec, AND CLIP visual vec; high aesthetic, sharp eyes, Paris GPS
            a_triple = _insert_photo_asset(
                conn, lib_id, rel_path="2026/triple.jpg", user_caption="Golden sunset over Seine", rating=5
            )
            # a_blink: matches all signals but has a blinking face
            a_blink = _insert_photo_asset(
                conn, lib_id, rel_path="2026/blink.jpg", user_caption="Golden sunset portrait", rating=4
            )
            # a_clutter: low aesthetic screenshot/clutter in Tokyo
            a_clutter = _insert_photo_asset(
                conn, lib_id, rel_path="2026/clutter.jpg", user_caption="Golden sunset screenshot", rating=1
            )
            # a_vis_only: no caption keywords, only matches CLIP visual vector
            a_vis_only = _insert_photo_asset(
                conn, lib_id, rel_path="2026/vis_only.jpg", user_caption="Quiet afternoon", rating=3
            )

            for aid in (a_triple, a_blink, a_clutter, a_vis_only):
                assets_q.sync_asset_search_doc(conn, aid)

            # Text embeddings (384-d)
            q_text = _unit_vec(384, 5)
            search_q.upsert_text_embedding(
                conn,
                asset_id=a_triple,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(384, 5),
                doc_sha256="sha_triple",
                captured_year=2026,
                library_id=lib_id,
            )
            search_q.upsert_text_embedding(
                conn,
                asset_id=a_blink,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(384, 5, secondary_axis=6, secondary_weight=0.2),
                doc_sha256="sha_blink",
                captured_year=2026,
                library_id=lib_id,
            )
            search_q.upsert_text_embedding(
                conn,
                asset_id=a_clutter,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(384, 20),
                doc_sha256="sha_clutter",
                captured_year=2026,
                library_id=lib_id,
            )

            # Visual embeddings (512-d) + aesthetic/clutter scores
            q_vis = _unit_vec(512, 11)
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_triple,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=8.9,
                clutter_score=0.05,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_vis_only,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11, secondary_axis=12, secondary_weight=0.05),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=7.8,
                clutter_score=0.12,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_blink,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11, secondary_axis=13, secondary_weight=0.3),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=8.2,
                clutter_score=0.09,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_clutter,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 40),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=2.5,
                clutter_score=0.92,
                is_clutter_candidate=True,
            )

            # Faces with T1.1 blink / eye sharpness / smile metrics
            f_open = faces_q.upsert_face_detection(
                conn,
                asset_id=a_triple,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.15,
                bbox_h=0.2,
                landmarks_5pt=[[0.25, 0.25]] * 5,
                det_score=0.98,
                quality_score=0.92,
                embedding_f32=_unit_vec(512, 1),
                ear_min=0.31,
                eye_sharpness=145.5,
                smile_score=0.84,
                is_blinking=False,
            )
            f_blink = faces_q.upsert_face_detection(
                conn,
                asset_id=a_blink,
                bbox_x=0.3,
                bbox_y=0.2,
                bbox_w=0.15,
                bbox_h=0.2,
                landmarks_5pt=[[0.35, 0.25]] * 5,
                det_score=0.96,
                quality_score=0.88,
                embedding_f32=_unit_vec(512, 2),
                ear_min=0.14,
                eye_sharpness=42.0,
                smile_score=0.20,
                is_blinking=True,
            )
            assert f_open > 0 and f_blink > 0

            # GPS R-Tree entries (Paris vs Tokyo)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_triple, 48.8566, 2.3522)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_blink, 48.8606, 2.3376)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_clutter, 35.6762, 139.6503)

        with db.read_conn() as conn:
            # 1. 3-way RRF search
            resp = search_q.hybrid_search(
                conn,
                q="golden sunset",
                query_vector=q_text,
                visual_query_vector=q_vis,
            )
            assert resp.mode == "hybrid"
            assert resp.items[0].id == a_triple
            assert resp.items[0].keyword_rank is not None
            assert resp.items[0].semantic_rank == 1
            assert resp.items[0].visual_rank == 1
            assert resp.items[0].aesthetic_score == pytest.approx(8.9)
            assert resp.items[0].has_blinking_face is False

            # a_vis_only must appear via visual channel with visual_rank populated
            vis_item = next(it for it in resp.items if it.id == a_vis_only)
            assert vis_item.keyword_rank is None
            assert vis_item.visual_rank == 2

            # a_blink reports has_blinking_face=True
            blink_item = next(it for it in resp.items if it.id == a_blink)
            assert blink_item.has_blinking_face is True

            # 2. Filters on hybrid_search
            filtered = search_q.hybrid_search(
                conn,
                q="golden sunset",
                query_vector=q_text,
                visual_query_vector=q_vis,
                min_aesthetic=8.0,
                exclude_blinks=True,
                exclude_clutter=True,
                bbox=(48.0, 49.5, 1.5, 3.0),
            )
            assert [it.id for it in filtered.items] == [a_triple]

            # 3. Same filters on list_assets()
            listed_all = assets_q.list_assets(conn)
            assert listed_all.total_count == 4
            assert next(it for it in listed_all.items if it.id == a_blink).has_blinking_face is True
            assert next(it for it in listed_all.items if it.id == a_clutter).is_clutter_candidate is True

            listed_clean = assets_q.list_assets(
                conn,
                min_aesthetic=7.5,
                exclude_blinks=True,
                exclude_clutter=True,
            )
            assert {it.id for it in listed_clean.items} == {a_triple, a_vis_only}

            listed_paris = assets_q.list_assets(conn, bbox=(48.5, 49.0, 2.0, 2.6))
            assert {it.id for it in listed_paris.items} == {a_triple, a_blink}

            # 4. FaceDetectionOut & AssetDetail hydration of T1.1 metrics
            detail = assets_q.get_asset_detail(conn, a_blink)
            assert detail is not None
            assert detail.has_blinking_face is True
            assert len(detail.faces) == 1
            assert detail.faces[0].is_blinking is True
            assert detail.faces[0].ear_min == pytest.approx(0.14)
            assert detail.faces[0].eye_sharpness == pytest.approx(42.0)
            assert detail.faces[0].smile_score == pytest.approx(0.20)

        # 5. update_face_culling_metrics updates an existing face
        with db.write_tx() as conn:
            ok = faces_q.update_face_culling_metrics(
                conn,
                f_blink,
                ear_min=0.29,
                eye_sharpness=110.0,
                smile_score=0.72,
                is_blinking=False,
            )
            assert ok is True
        with db.read_conn() as conn:
            updated_face = faces_q.get_face_detection(conn, f_blink)
            assert updated_face is not None
            assert updated_face.is_blinking is False
            assert updated_face.ear_min == pytest.approx(0.29)
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


def test_map_clusters_and_trip_route(tmp_path: Path) -> None:
    """Verify low-zoom clustering vs high-zoom pins in get_map_clusters and chronological get_trip_route."""
    db = Database(tmp_path / "map.db")
    try:
        db.migrate()
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Trips', '/tmp/map_lib') RETURNING id"
                ).fetchone()["id"]
            )
            a_p1 = _insert_photo_asset(
                conn, lib_id, rel_path="2025/paris_1.jpg", captured_at="2025-05-01T09:00:00Z", year=2025, month=5, day=1
            )
            a_p2 = _insert_photo_asset(
                conn, lib_id, rel_path="2025/paris_2.jpg", captured_at="2025-05-01T14:00:00Z", year=2025, month=5, day=1
            )
            a_lyon = _insert_photo_asset(
                conn, lib_id, rel_path="2025/lyon_1.jpg", captured_at="2025-05-03T11:00:00Z", year=2025, month=5, day=3
            )
            a_tokyo = _insert_photo_asset(
                conn, lib_id, rel_path="2024/tokyo_1.jpg", captured_at="2024-10-12T18:00:00Z", year=2024, month=10, day=12
            )
            a_nogps = _insert_photo_asset(
                conn, lib_id, rel_path="2025/indoor.jpg", captured_at="2025-05-02T10:00:00Z", year=2025, month=5, day=2
            )

            # Two close Paris points, one Lyon point, one Tokyo point
            map_ocr_q.upsert_asset_gps_rtree(conn, a_p1, 48.8566, 2.3522)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_p2, 48.8606, 2.3376)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_lyon, 45.7640, 4.8357)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_tokyo, 35.6762, 139.6503)

            conn.execute(
                """
                INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                VALUES
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Lyon', 'France / Lyon', 'exif_gps'),
                    (?, 'JP', 'Japan', 'Tokyo', 'Japan / Tokyo', 'exif_gps')
                """,
                (a_p1, a_p2, a_lyon, a_tokyo),
            )

            with pytest.raises(ValueError):
                map_ocr_q.upsert_asset_gps_rtree(conn, a_p1, 95.0, 2.0)

            trip = collections_q.create_collection(
                conn,
                CollectionCreate(name="France 2025", kind="trip"),
            )
            # Add out of chronological order + include non-GPS asset
            collections_q.add_collection_items(conn, trip.id, [a_lyon, a_nogps, a_p2, a_p1])

        with db.read_conn() as conn:
            # Low zoom world view: Paris points merge into a cluster of count=2, Tokyo is separate
            low = map_ocr_q.get_map_clusters(
                conn, min_lat=-85.0, max_lat=85.0, min_lon=-180.0, max_lon=180.0, zoom=4
            )
            assert low.total_geotagged == 4
            assert low.total_in_viewport == 4
            paris_cluster = next(c for c in low.clusters if c.count >= 2)
            assert paris_cluster.is_cluster is True
            assert paris_cluster.asset_id is None
            assert paris_cluster.cover_micro_url is not None
            assert len(paris_cluster.bbox) == 4
            assert paris_cluster.place_label is not None

            # Year filter restricts to 2024 Tokyo only
            low_2024 = map_ocr_q.get_map_clusters(
                conn,
                min_lat=-85.0,
                max_lat=85.0,
                min_lon=-180.0,
                max_lon=180.0,
                zoom=4,
                year_min=2024,
                year_max=2024,
            )
            assert low_2024.total_geotagged == 1
            assert len(low_2024.clusters) == 1
            assert low_2024.clusters[0].is_cluster is False
            assert low_2024.clusters[0].asset_id == a_tokyo
            assert low_2024.clusters[0].place_label == "Tokyo, Japan"

            # High zoom (>=14) over Paris returns individual pins
            high = map_ocr_q.get_map_clusters(
                conn, min_lat=48.80, max_lat=48.90, min_lon=2.25, max_lon=2.45, zoom=15
            )
            assert high.total_geotagged == 4
            assert high.total_in_viewport == 2
            assert len(high.clusters) == 2
            assert all(not c.is_cluster and c.count == 1 for c in high.clusters)
            assert {c.asset_id for c in high.clusters} == {a_p1, a_p2}

            # Trip route returns chronologically sorted GPS stops only
            route = map_ocr_q.get_trip_route(conn, trip.id)
            assert route.collection_id == trip.id
            assert [p.asset_id for p in route.points] == [a_p1, a_p2, a_lyon]
            assert route.points[0].place_label == "Paris, France"
            assert route.points[2].place_label == "Lyon, France"
            assert route.points[0].micro_url == f"/media/proxy/{a_p1}/micro_320"

        # Smart Collection with bbox + aesthetic_score rules (Map Lasso -> Save Area as Smart Collection)
        with db.write_tx() as conn:
            conn.execute("UPDATE assets SET aesthetic_score = 8.6 WHERE id = ?", (a_p1,))
            conn.execute("UPDATE assets SET aesthetic_score = 5.1 WHERE id = ?", (a_p2,))
            conn.execute("UPDATE assets SET aesthetic_score = 9.0 WHERE id = ?", (a_tokyo,))
            smart = collections_q.create_collection(
                conn,
                CollectionCreate(
                    name="Paris High Quality",
                    kind="smart",
                    smart_query_json={
                        "match": "all",
                        "rules": [
                            {"field": "bbox", "op": "eq", "value": "48.80,48.90,2.25,2.45"},
                            {"field": "aesthetic_score", "op": "gte", "value": 8.0},
                        ],
                    },
                ),
            )
        with db.read_conn() as conn:
            res_smart = collections_q.evaluate_smart_query(conn, smart.smart_query_json or "{}")
            assert [it.id for it in res_smart.items] == [a_p1]
            assert res_smart.items[0].aesthetic_score == pytest.approx(8.6)
    finally:
        db.close()


def test_asset_ocr_upsert_detail_and_instant_fts_search(tmp_path: Path) -> None:
    """Verify upsert_asset_ocr mirrors into asset_search_docs + FTS5 so hybrid_search finds it immediately."""
    db = Database(tmp_path / "ocr.db")
    try:
        db.migrate()
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Docs', '/tmp/ocr_lib') RETURNING id"
                ).fetchone()["id"]
            )
            a_note = _insert_photo_asset(conn, lib_id, rel_path="2026/chalet_card.jpg")
            a_other = _insert_photo_asset(conn, lib_id, rel_path="2026/mountain.jpg")
            assets_q.sync_asset_search_doc(conn, a_other)

            blocks = [
                {"text": "Guest Wi-Fi password: AlpinePeak42", "confidence": 0.97, "box": [[10, 10], [200, 10], [200, 40], [10, 40]]},
                {"text": "Checkout 11:00 AM", "confidence": 0.94},
            ]
            ocr_res = map_ocr_q.upsert_asset_ocr(
                conn,
                asset_id=a_note,
                full_text="Guest Wi-Fi password: AlpinePeak42\nCheckout 11:00 AM",
                blocks=blocks,
                model_version="rapidocr-ppocrv4",
            )
            assert ocr_res.asset_id == a_note
            assert "Wi-Fi password" in ocr_res.full_text
            assert len(ocr_res.blocks) == 2
            assert ocr_res.model_version == "rapidocr-ppocrv4"

        with db.read_conn() as conn:
            fetched = map_ocr_q.get_asset_ocr(conn, a_note)
            assert fetched is not None
            assert fetched.full_text == ocr_res.full_text
            assert len(fetched.blocks) == 2
            assert map_ocr_q.get_asset_ocr(conn, a_other) is None

            detail = assets_q.get_asset_detail(conn, a_note)
            assert detail is not None
            assert detail.ocr_full_text == ocr_res.full_text
            assert len(detail.ocr_blocks) == 2

            # Immediately searchable via hybrid_search(q="Wi-Fi password")!
            found = search_q.hybrid_search(conn, q="Wi-Fi password")
            assert [it.id for it in found.items] == [a_note]
            assert found.items[0].keyword_rank == 1

        # Updating user_caption triggers sync_asset_search_doc and must preserve OCR text in FTS5
        with db.write_tx() as conn:
            assets_q.update_asset(conn, a_note, AssetUpdateRequest(user_caption="Chalet welcome card"))

        with db.read_conn() as conn:
            still_found = search_q.hybrid_search(conn, q="AlpinePeak42")
            assert [it.id for it in still_found.items] == [a_note]
    finally:
        db.close()


def test_dependencies_cpu_only_onnx_and_fastembed_clip_models() -> None:
    """Verify strict 0 MiB VRAM CPU-only ONNX providers, fastembed 512-d CLIP pair, and rapidocr."""
    import fastembed
    import onnxruntime
    import rapidocr_onnxruntime

    providers = onnxruntime.get_available_providers()
    assert "CPUExecutionProvider" in providers
    assert "CUDAExecutionProvider" not in providers
    assert "TensorrtExecutionProvider" not in providers

    img_models = {m["model"]: m["dim"] for m in fastembed.ImageEmbedding.list_supported_models()}
    txt_models = {m["model"]: m["dim"] for m in fastembed.TextEmbedding.list_supported_models()}
    assert img_models.get("Qdrant/clip-ViT-B-32-vision") == 512
    assert txt_models.get("Qdrant/clip-ViT-B-32-text") == 512
    assert hasattr(rapidocr_onnxruntime, "RapidOCR")
