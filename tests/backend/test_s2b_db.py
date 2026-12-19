"""Sprint 2B Wave 1 DB tests: Migration 0008, Video Intelligence, Masks, LUT/Vendor DTOs & cloud_ask."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import masks as masks_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import video_intel as video_q
from mirrormere.models import (
    AskMessage,
    AskProposedBook,
    AskProposedCollection,
    AskRequest,
    AskResponse,
    BookExportRequest,
    BookExportResult,
    CloudApproveRequest,
    CloudEstimateRequest,
    LocalMaskAdjustment,
    LutInfoOut,
    LutListResponse,
    ParametricRecipe,
    PhotoBookCreateRequest,
    SmartQueryAst,
    SmartRule,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret


def _unit_vec(
    dim: int,
    primary_axis: int,
    secondary_axis: int | None = None,
    secondary_weight: float = 0.0,
) -> bytes:
    vec = np.zeros(dim, dtype=np.float32)
    vec[primary_axis % dim] = 1.0
    if secondary_axis is not None and secondary_weight != 0.0:
        vec[secondary_axis % dim] += float(secondary_weight)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec.tobytes()


def _insert_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    captured_at: str = "2026-07-20T15:30:00.000Z",
    year: int = 2026,
    month: int = 7,
    day: int = 20,
    duration_ms: int | None = None,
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
            width, height, aspect_ratio, duration_ms,
            captured_at_utc, captured_year, captured_month, captured_day,
            status, user_caption
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1500000, 1753000000000000000,
                1920, 1080, 1.7778, ?, ?, ?, ?, ?, 'active', ?)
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
            mime_type,
            duration_ms,
            captured_at,
            year,
            month,
            day,
            user_caption,
        ),
    ).fetchone()
    return int(row["id"])


def test_migration_0008_upgrade_from_0007(tmp_path: Path) -> None:
    """Upgrade 0007 -> 0008 with VACUUM INTO backup, preserving rows, FTS5, and append-only triggers."""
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
        "0007_sprint2a_visual_cull_map_ocr.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3, 4, 5, 6, 7]
        assert r1.current_version == 7

        conn.execute("BEGIN IMMEDIATE")
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('Lib', '/tmp/s2b_lib') RETURNING id"
            ).fetchone()["id"]
        )
        photo_id = _insert_asset(
            conn,
            lib_id,
            rel_path="2026/sunset_coast.jpg",
            user_caption="Golden lighthouse sunset over Oregon coast",
        )
        # Populate pre-0008 asset_search_docs manually (8 columns, before transcript_text existed)
        conn.execute(
            """
            INSERT INTO asset_search_docs (
                asset_id, title_caption, vlm_description, tags_text,
                people_names, location_text, camera_text, path_text, ocr_text, doc_sha256
            )
            VALUES (?, 'Golden lighthouse sunset', 'Coastal cliff view', 'lighthouse sunset',
                    '', 'Oregon', '', '2026/sunset_coast.jpg sunset_coast.jpg', '', 'pre_v8_sha')
            """,
            (photo_id,),
        )

        # Customize an existing lane and insert pre-existing job, approval, and ledger row
        conn.execute("UPDATE pipeline_lanes SET concurrency_limit = 6 WHERE lane = 'thumbs'")
        pre_job_id = int(
            conn.execute(
                """
                INSERT INTO jobs (lane, job_type, asset_id, dedupe_key, status)
                VALUES ('thumbs', 'thumb_gen', ?, 'thumb:pre_v8', 'succeeded')
                RETURNING id
                """,
                (photo_id,),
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
                (f"[{photo_id}]",),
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
                (ap_id, photo_id),
            ).fetchone()["id"]
        )
        conn.execute("COMMIT")

        # Upgrade 0007 -> 0008
        (migs_dir / "0008_sprint2b_video_luts_masks_ask.sql").write_text(
            (real_migs / "0008_sprint2b_video_luts_masks_ask.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [8]
        assert r2.current_version == 8
        assert r2.backup_path is not None and r2.backup_path.is_file()

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 8

        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # Pre-existing rows & customizations survived
        assert (
            conn.execute(
                "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'thumbs'"
            ).fetchone()["concurrency_limit"]
            == 6
        )
        assert (
            conn.execute("SELECT status FROM jobs WHERE id = ?", (pre_job_id,)).fetchone()["status"]
            == "succeeded"
        )
        assert (
            conn.execute(
                "SELECT operation_type FROM ai_approvals WHERE id = ?", (ap_id,)
            ).fetchone()["operation_type"]
            == "cloud_edit_propose"
        )
        assert (
            conn.execute(
                "SELECT estimated_cost_usd FROM ai_usage_ledger WHERE id = ?", (ledger_id,)
            ).fetchone()["estimated_cost_usd"]
            == pytest.approx(0.01)
        )

        # Append-only triggers on ai_usage_ledger still active
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE ai_usage_ledger SET estimated_cost_usd = 0.0 WHERE id = ?", (ledger_id,)
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

        # Pre-existing FTS5 document rebuilt cleanly and searchable
        fts_res = search_q.hybrid_search(conn, q="lighthouse", mode="keyword")
        assert [item.id for item in fts_res.items] == [photo_id]

        # audio_cpu lane seeded and pipeline status validates all 9 lanes
        status = jobs_q.get_pipeline_status(conn)
        lane_map = {ln.lane: ln for ln in status.lanes}
        assert len(lane_map) == 9
        assert "audio_cpu" in lane_map
        assert lane_map["audio_cpu"].lane_order == 48
        assert lane_map["audio_cpu"].concurrency_limit == 1
        assert lane_map["audio_cpu"].state == "running"

        # Default Sprint 2B settings seeded
        assert settings_q.get_setting(conn, "audio_transcription_enabled") == "false"
        assert settings_q.get_setting(conn, "whisper_model") == "large-v3-turbo"

        # New video job types accepted
        conn.execute("BEGIN IMMEDIATE")
        j1, c1 = jobs_q.enqueue_job(
            conn,
            lane="visual_embed_cpu",
            job_type="video_keyframes",
            dedupe_key=f"vkf:{photo_id}",
            asset_id=photo_id,
        )
        j2, c2 = jobs_q.enqueue_job(
            conn,
            lane="audio_cpu",
            job_type="video_transcribe",
            dedupe_key=f"vtr:{photo_id}",
            asset_id=photo_id,
        )
        conn.execute("COMMIT")
        assert c1 and j1 > 0
        assert c2 and j2 > 0
    finally:
        conn.close()


def test_video_keyframes_visual_search_and_sprites(tmp_path: Path) -> None:
    """Upsert keyframes + vec_video_keyframes + sprite metadata and verify matched_timestamp_sec."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Videos', '/tmp/vids') RETURNING id"
                ).fetchone()["id"]
            )
            vid1 = _insert_asset(
                conn,
                lib_id,
                rel_path="2026/birthday_party.mp4",
                media_type="video",
                mime_type="video/mp4",
                duration_ms=45_000,
            )
            vid2 = _insert_asset(
                conn,
                lib_id,
                rel_path="2026/mountain_hike.mov",
                media_type="video",
                mime_type="video/quicktime",
                duration_ms=60_000,
            )

            sprite_meta = {
                "cols": 4,
                "rows": 3,
                "frame_w": 160,
                "frame_h": 90,
                "interval_sec": 4.0,
                "count": 12,
            }
            kfs1 = video_q.upsert_video_keyframes(
                conn,
                vid1,
                [
                    {
                        "timestamp_sec": 2.0,
                        "rel_path": "video_keyframes/1_0002.webp",
                        "width": 320,
                        "height": 180,
                        "embedding": _unit_vec(512, 10),
                    },
                    {
                        "timestamp_sec": 12.5,
                        "rel_path": "video_keyframes/1_0012.webp",
                        "width": 320,
                        "height": 180,
                        "embedding": _unit_vec(512, 42),
                    },
                    {
                        "timestamp_sec": 28.0,
                        "rel_path": "video_keyframes/1_0028.webp",
                        "width": 320,
                        "height": 180,
                        "embedding": _unit_vec(512, 11),
                    },
                ],
                sprite_rel_path="video_sprites/1_sprite.webp",
                sprite_meta=sprite_meta,
            )
            assert len(kfs1) == 3
            assert kfs1[1].timestamp_sec == pytest.approx(12.5)
            assert kfs1[1].thumb_url == f"/media/video-keyframe/{kfs1[1].id}"

            video_q.upsert_video_keyframes(
                conn,
                vid2,
                [
                    {
                        "timestamp_sec": 5.0,
                        "rel_path": "video_keyframes/2_0005.webp",
                        "width": 320,
                        "height": 180,
                        "embedding": _unit_vec(512, 99),
                    },
                ],
            )

        with db.read_conn() as rconn:
            # Direct keyframe search returns exact timestamp_sec for best frame
            q_cake = _unit_vec(512, 42)
            kf_hits = video_q.search_video_keyframes(rconn, q_cake, top_k=10)
            assert len(kf_hits) >= 1
            top_aid, top_ts, top_sim = kf_hits[0]
            assert top_aid == vid1
            assert top_ts == pytest.approx(12.5)
            assert top_sim > 0.99

            # hybrid_search with visual_query_vector attaches matched_timestamp_sec & sprite fields
            res = search_q.hybrid_search(rconn, visual_query_vector=q_cake, mode="semantic")
            assert len(res.items) >= 1
            first = res.items[0]
            assert first.id == vid1
            assert first.matched_timestamp_sec == pytest.approx(12.5)
            assert first.video_sprite_url == f"/media/video-sprite/{vid1}"
            assert first.video_sprite_meta == sprite_meta

            # list_assets and get_asset_detail hydrate video sprite + video_intelligence
            listed = assets_q.list_assets(rconn)
            v1_summary = next(item for item in listed.items if item.id == vid1)
            assert v1_summary.video_sprite_url == f"/media/video-sprite/{vid1}"
            assert v1_summary.video_sprite_meta == sprite_meta

            detail = assets_q.get_asset_detail(rconn, vid1)
            assert detail is not None
            assert detail.video_intelligence is not None
            assert detail.video_intelligence.sprite_url == f"/media/video-sprite/{vid1}"
            assert detail.video_intelligence.sprite_meta == sprite_meta
            assert len(detail.video_intelligence.keyframes) == 3
            assert video_q.get_video_sprite_rel_path(rconn, vid1) == "video_sprites/1_sprite.webp"
            assert (
                video_q.get_video_keyframe_rel_path(rconn, kfs1[0].id)
                == "video_keyframes/1_0002.webp"
            )

        # Cascade delete cleans up video_keyframes AND vec_video_keyframes
        with db.write_tx() as conn:
            conn.execute("DELETE FROM assets WHERE id = ?", (vid1,))
        with db.read_conn() as rconn:
            assert (
                rconn.execute(
                    "SELECT COUNT(*) FROM video_keyframes WHERE asset_id = ?", (vid1,)
                ).fetchone()[0]
                == 0
            )
            assert (
                rconn.execute(
                    "SELECT COUNT(*) FROM vec_video_keyframes WHERE asset_id = ?", (vid1,)
                ).fetchone()[0]
                == 0
            )
    finally:
        db.close()


def test_video_transcripts_fts5_and_matched_timestamp(tmp_path: Path) -> None:
    """replace_video_transcript mirrors into asset_search_docs/FTS5 and yields exact matched_timestamp_sec."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Trips', '/tmp/trips') RETURNING id"
                ).fetchone()["id"]
            )
            vid_id = _insert_asset(
                conn,
                lib_id,
                rel_path="2026/monterey_boat.mov",
                media_type="video",
                mime_type="video/quicktime",
                duration_ms=35_000,
            )
            segs = video_q.replace_video_transcript(
                conn,
                vid_id,
                [
                    {
                        "start_sec": 1.2,
                        "end_sec": 4.8,
                        "text": "Heading out of Monterey harbor on a calm morning.",
                        "language": "en",
                    },
                    {
                        "start_sec": 18.4,
                        "end_sec": 22.9,
                        "text": "Look at that humpback whale breaching right next to the bow!",
                        "language": "en",
                    },
                    {
                        "start_sec": 27.0,
                        "end_sec": 30.5,
                        "text": "Everyone cheer, that was incredible.",
                        "language": "en",
                    },
                ],
                model_version="faster-whisper-large-v3-turbo",
            )
            assert len(segs) == 3

        with db.read_conn() as rconn:
            # Verify transcript_text stored in asset_search_docs
            doc_row = rconn.execute(
                "SELECT transcript_text FROM asset_search_docs WHERE asset_id = ?", (vid_id,)
            ).fetchone()
            assert doc_row is not None
            assert "humpback whale" in doc_row["transcript_text"]

            # Direct transcript timestamp lookup
            assert video_q.find_transcript_match_timestamp(rconn, vid_id, "whale") == pytest.approx(
                18.4
            )
            assert video_q.find_transcript_match_timestamp(
                rconn, vid_id, "Monterey harbor"
            ) == pytest.approx(1.2)
            assert video_q.find_transcript_match_timestamp(rconn, vid_id, "xylophone") is None

            # FTS5 keyword search via hybrid_search finds video & attaches matched_timestamp_sec
            res = search_q.hybrid_search(rconn, q="humpback whale", mode="keyword")
            assert len(res.items) == 1
            hit = res.items[0]
            assert hit.id == vid_id
            assert hit.matched_timestamp_sec == pytest.approx(18.4)
            assert hit.snippet is not None and "whale" in hit.snippet.lower()

            # AssetDetail includes transcript segments
            detail = assets_q.get_asset_detail(rconn, vid_id)
            assert detail is not None
            assert detail.video_intelligence is not None
            assert len(detail.video_intelligence.transcript_segments) == 3
            assert detail.video_intelligence.transcript_segments[1].start_sec == pytest.approx(18.4)
    finally:
        db.close()


def test_parametric_luts_masks_and_vendor_profiles(tmp_path: Path) -> None:
    """Verify ParametricRecipe LUT + LocalMaskAdjustment persistence, asset_masks CRUD, and vendor DTOs."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Studio', '/tmp/studio') RETURNING id"
                ).fetchone()["id"]
            )
            aid = _insert_asset(conn, lib_id, rel_path="2026/portrait.jpg")

            recipe = ParametricRecipe(
                exposure_ev=0.35,
                shadows=22.0,
                lut_id="film_portra_subtle",
                lut_strength=0.45,
                masks=[
                    LocalMaskAdjustment(
                        mask_type="subject",
                        feather=6.0,
                        invert=False,
                        exposure_ev=0.4,
                        contrast=8.0,
                        temp_shift=5.0,
                        vibrance=10.0,
                    ),
                    LocalMaskAdjustment(
                        mask_type="sky",
                        feather=12.0,
                        invert=False,
                        exposure_ev=-0.65,
                        temp_shift=-6.0,
                    ),
                ],
            )
            saved = edits_q.save_edit_stack(conn, aid, recipe, note="Portra + Subject/Sky masks")
            assert saved.recipe.lut_id == "film_portra_subtle"
            assert saved.recipe.lut_strength == pytest.approx(0.45)
            assert len(saved.recipe.masks) == 2
            assert saved.recipe.masks[0].mask_type == "subject"
            assert saved.recipe.masks[1].exposure_ev == pytest.approx(-0.65)

            # Upsert cached masks & verify overwrite on conflict
            m1 = masks_q.upsert_asset_mask(
                conn,
                asset_id=aid,
                mask_type="subject",
                rel_path="masks/1_subject_v1.png",
                width=1280,
                height=853,
                engine="birefnet_lite",
            )
            assert m1.mask_url == f"/media/mask/{aid}/subject"
            m1_updated = masks_q.upsert_asset_mask(
                conn,
                asset_id=aid,
                mask_type="subject",
                rel_path="masks/1_subject_v2.png",
                width=2560,
                height=1706,
                engine="birefnet_lite_hd",
            )
            assert m1_updated.width == 2560
            assert m1_updated.engine == "birefnet_lite_hd"

            masks_q.upsert_asset_mask(
                conn,
                asset_id=aid,
                mask_type="sky",
                rel_path="masks/1_sky.png",
                width=1280,
                height=853,
                engine="depth_anything_v2_small",
            )

            # Invalid mask_type rejected by DB CHECK constraint
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO asset_masks (asset_id, mask_type, rel_path, width, height, engine, created_at)
                    VALUES (?, 'invalid_mask', 'masks/bad.png', 100, 100, 'test', '2026-01-01T00:00:00Z')
                    """,
                    (aid,),
                )

        with db.read_conn() as rconn:
            active = edits_q.get_active_edit_stack(rconn, aid)
            assert active is not None
            assert active.recipe.lut_id == "film_portra_subtle"
            assert len(active.recipe.masks) == 2

            listed_masks = masks_q.list_asset_masks(rconn, aid)
            assert [m.mask_type for m in listed_masks] == ["sky", "subject"]
            assert masks_q.get_asset_mask(rconn, aid, "subject") is not None
            assert masks_q.get_asset_mask(rconn, aid, "depth_foreground") is None
            assert masks_q.get_asset_mask_rel_path(rconn, aid, "subject") == "masks/1_subject_v2.png"

            detail = assets_q.get_asset_detail(rconn, aid)
            assert detail is not None
            assert detail.video_intelligence is None
            assert len(detail.available_masks) == 2

        # LUT and Print-Vendor Book DTOs validate cleanly
        lut_list = LutListResponse(
            items=[
                LutInfoOut(
                    id="film_portra_subtle",
                    name="Portra Subtle",
                    description="Warm skin tones and gentle highlight roll-off.",
                    category="film_color",
                    is_builtin=True,
                    preview_swatches=["#D9A77E", "#E6C7A8", "#5B6E68"],
                )
            ]
        )
        assert lut_list.items[0].id == "film_portra_subtle"

        for vendor in ("standard", "blurb", "saal_digital", "whitewall", "artifact_uprising"):
            req = BookExportRequest(format="pdf", vendor_profile=vendor)
            assert req.vendor_profile == vendor
        res = BookExportResult(
            book_id=1,
            format="pdf",
            output_path="/tmp/book.pdf",
            download_filename="book.pdf",
            page_count=20,
            byte_size=123456,
            vendor_profile="blurb",
            preflight_notes=["Blurb 300 DPI verified", "Even interior page count enforced"],
        )
        assert res.vendor_profile == "blurb"
        assert len(res.preflight_notes) == 2
    finally:
        db.close()


def test_cloud_ask_estimate_guardrails_and_dtos(tmp_path: Path) -> None:
    """Verify cloud_ask text+metadata pricing on gemini-4-neon, 5-layer guardrails, and Ask DTOs."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        # 1. Estimate with empty asset_ids (archive-wide question) works for cloud_ask
        with db.read_conn() as rconn:
            est = edits_q.estimate_cloud_operation(
                rconn,
                CloudEstimateRequest(
                    operation_type="cloud_ask",
                    asset_ids=[],
                    instruction="Show me sharp photos of Alice in Italy during autumn.",
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est.operation_type == "cloud_ask"
            assert est.model_id == "gemini-4-neon"
            assert est.asset_count == 0
            assert est.estimated_cost_usd > 0.0
            assert est.estimated_cost_usd < 0.05
            assert est.estimated_payload_mb < 0.05
            assert "text+metadata" in est.pricing_note
            assert est.api_key_configured is False

        # 2. Guardrail blocks when API key missing
        with db.write_tx() as conn:
            with pytest.raises(edits_q.CloudGuardrailError) as exc_key:
                edits_q.create_cloud_approval_and_job(
                    conn,
                    CloudApproveRequest(
                        operation_type="cloud_ask",
                        asset_ids=[],
                        instruction="Find sunset photos",
                        user_confirmed=True,
                    ),
                    data_dir=data_dir,
                    use_keyring=False,
                )
            assert exc_key.value.code == "CLOUD_API_KEY_MISSING"

        # Configure API key
        set_secret(GEMINI_API_KEY_NAME, "test-gemini-key-s2b", data_dir=data_dir, use_keyring=False)

        # 3. Guardrail blocks in offline mode
        with db.write_tx() as conn:
            settings_q.patch_settings(conn, {"offline_mode": "true"})
            with pytest.raises(edits_q.CloudGuardrailError) as exc_off:
                edits_q.create_cloud_approval_and_job(
                    conn,
                    CloudApproveRequest(
                        operation_type="cloud_ask",
                        asset_ids=[],
                        instruction="Find sunset photos",
                        user_confirmed=True,
                    ),
                    data_dir=data_dir,
                    use_keyring=False,
                )
            assert exc_off.value.code == "CLOUD_OFFLINE"
            settings_q.patch_settings(conn, {"offline_mode": "false"})

        # 4. Approved cloud_ask writes ai_approvals(scope_type='query') + enqueues cloud_optin job
        with db.write_tx() as conn:
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_ask",
                    asset_ids=[],
                    instruction="Draft a 20-page Italy autumn photo book",
                    user_confirmed=True,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert approval.approval_id > 0
            assert approval.job_id > 0
            assert approval.model_id == "gemini-4-neon"

            ok, block_reason, ap_row = edits_q.validate_cloud_approval(
                conn, approval.approval_id, []
            )
            assert ok is True
            assert block_reason is None
            assert ap_row is not None
            assert ap_row["scope_type"] == "query"
            assert ap_row["operation_type"] == "cloud_ask"

            job_row = conn.execute(
                "SELECT lane, job_type, approval_id FROM jobs WHERE id = ?", (approval.job_id,)
            ).fetchone()
            assert job_row["lane"] == "cloud_optin"
            assert job_row["job_type"] == "cloud_ask"
            assert job_row["approval_id"] == approval.approval_id

        # 5. Ask Mirrormere DTOs validate end-to-end
        ask_req = AskRequest(
            question="Show me sharp autumn photos in Italy and draft a book.",
            history=[AskMessage(role="user", content="Hello"), AskMessage(role="assistant", content="Ready.")],
            provider="local",
        )
        assert ask_req.provider == "local"
        ask_resp = AskResponse(
            answer="Found 12 sharp autumn photos from Italy.",
            provider_used="llama-server",
            cited_assets=[],
            proposed_collection=AskProposedCollection(
                name="Italy Autumn Picks",
                smart_query=SmartQueryAst(
                    match="all",
                    rules=[SmartRule(field="country", op="eq", value="Italy")],
                ),
            ),
            proposed_book=AskProposedBook(
                title="Autumn in Italy",
                subtitle="Highlights",
                asset_ids=[1, 2, 3],
            ),
            tool_calls_summary=["search_catalog(country='Italy', exclude_blinks=True)"],
        )
        assert ask_resp.proposed_collection is not None
        assert ask_resp.proposed_book is not None
    finally:
        db.close()


def test_create_photo_book_with_curated_asset_ids(tmp_path: Path) -> None:
    """PhotoBookCreateRequest.asset_ids deduplicates, filters active assets, and populates cover + spreads."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('BookLib', '/tmp/booklib') RETURNING id"
                ).fetchone()["id"]
            )
            a1 = _insert_asset(conn, lib_id, rel_path="2026/a1.jpg")
            a2 = _insert_asset(conn, lib_id, rel_path="2026/a2.jpg")
            a3 = _insert_asset(conn, lib_id, rel_path="2026/a3.jpg")
            a4 = _insert_asset(conn, lib_id, rel_path="2026/a4.jpg")
            a_hidden = _insert_asset(conn, lib_id, rel_path="2026/hidden.jpg")
            conn.execute("UPDATE assets SET status = 'hidden_in_app' WHERE id = ?", (a_hidden,))

            book = books_q.create_photo_book(
                conn,
                PhotoBookCreateRequest(
                    title="Autumn in Italy",
                    subtitle="Curated by Ask Mirrormere",
                    asset_ids=[a1, a2, a1, a_hidden, 999999, a3, a4],
                ),
            )
            assert book.title == "Autumn in Italy"
            assert book.slot_count == 4
            assert book.spread_count >= 2
            # Cover spread has first curated asset; subsequent spreads carry remaining active assets in order
            placed_ids = [
                slot.asset_id
                for spread in book.spreads
                for slot in spread.slots
                if slot.asset_id is not None
            ]
            assert placed_ids == [a1, a2, a3, a4]
    finally:
        db.close()


def test_faster_whisper_installed_and_ort_cpu_only() -> None:
    """Verify faster-whisper imports cleanly and onnxruntime remains 100% CPU-only (0 MiB VRAM)."""
    import faster_whisper
    import onnxruntime as ort

    providers = set(ort.get_available_providers())
    assert "CPUExecutionProvider" in providers
    assert "CUDAExecutionProvider" not in providers
    assert "TensorrtExecutionProvider" not in providers
    assert "ROCMExecutionProvider" not in providers
    assert hasattr(faster_whisper, "WhisperModel")
