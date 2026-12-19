"""Sprint 2C Wave 1 DB tests: Migration 0009, Likeness Refs, Darkroom Briefing, Taste Samples, Pets & Inbox/Tailscale."""

from __future__ import annotations

import json
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import briefing_taste as bt_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import visual_search as vs_q
from mirrormere.models import (
    CloudApproveRequest,
    CloudEstimateRequest,
    ClusterNameRequest,
    DarkroomBriefingResponse,
    FaceAssignRequest,
    LibraryCreate,
    LibraryUpdate,
    LikenessReferenceOut,
    ParametricRecipe,
    PersonCreateRequest,
    StaticGalleryExportRequest,
    StaticGalleryExportResult,
    TastePredictRequest,
    TastePredictResponse,
    TasteProfileResponse,
)
from mirrormere.secrets import (
    GEMINI_API_KEY_NAME,
    TAILSCALE_AUTH_TOKEN_NAME,
    ensure_or_rotate_bearer_token,
    get_secret_status,
    set_secret,
)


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
    width: int = 3000,
    height: int = 2000,
    captured_at: str = "2025-07-20T15:30:00.000Z",
    year: int = 2025,
    month: int = 7,
    day: int = 20,
    rating: int = 0,
    flag: str = "none",
    has_faces: int = 0,
    burst_group_id: int | None = None,
    sharpness_score: float | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    aspect = round(width / max(height, 1), 4)
    row = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, flag, has_faces, burst_group_id, sharpness_score, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1800000, 1753000000000000000,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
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
            width,
            height,
            aspect,
            captured_at,
            year,
            month,
            day,
            rating,
            flag,
            has_faces,
            burst_group_id,
            sharpness_score,
        ),
    ).fetchone()
    return int(row["id"])


def test_migration_0009_upgrade_from_0008(tmp_path: Path) -> None:
    """Upgrade 0008 -> 0009 with VACUUM INTO backup, preserving rows, FKs, and append-only triggers."""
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
        "0008_sprint2b_video_luts_masks_ask.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3, 4, 5, 6, 7, 8]
        assert r1.current_version == 8

        conn.execute("BEGIN IMMEDIATE")
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('Archive', '/tmp/s2c_lib') RETURNING id"
            ).fetchone()["id"]
        )
        asset_id = _insert_asset(conn, lib_id, rel_path="2025/family_portrait.jpg")

        # Pre-0009 person, cluster, face, approval, job, ledger & variant
        person_id = int(
            conn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('Clara', 'clara') RETURNING id"
            ).fetchone()["id"]
        )
        cluster_id = int(
            conn.execute(
                """
                INSERT INTO face_clusters (algorithm, face_count, status)
                VALUES ('chinese_whispers', 1, 'unreviewed')
                RETURNING id
                """
            ).fetchone()["id"]
        )
        mc_id = faces_q.ensure_face_model_config(conn)
        face_id = int(
            conn.execute(
                """
                INSERT INTO face_detections (
                    asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                    landmarks_5pt_json, det_score, quality_score, embedding_f32,
                    cluster_id, person_id, assignment_state
                )
                VALUES (?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.99, 0.9, ?, ?, ?, 'user_confirmed')
                RETURNING id
                """,
                (asset_id, mc_id, _unit_vec(512, 1), cluster_id, person_id),
            ).fetchone()["id"]
        )
        ap_id = int(
            conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, model_id, asset_count,
                    asset_ids_json, estimated_cost_usd, max_budget_usd, status
                )
                VALUES ('asset', 'cloud_cleanup_nano', 'gemini-nano-banana-3', 1, ?, 0.04, 0.10, 'consumed')
                RETURNING id
                """,
                (f"[{asset_id}]",),
            ).fetchone()["id"]
        )
        pre_job_id = int(
            conn.execute(
                """
                INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key, status)
                VALUES ('cloud_optin', 'cloud_cleanup_nano', ?, ?, 'pre_v9:job', 'succeeded')
                RETURNING id
                """,
                (asset_id, ap_id),
            ).fetchone()["id"]
        )
        ledger_id = int(
            conn.execute(
                """
                INSERT INTO ai_usage_ledger (
                    approval_id, asset_id, job_id, provider, model_id, operation_type,
                    estimated_cost_usd, status
                )
                VALUES (?, ?, ?, 'gemini', 'gemini-nano-banana-3', 'cloud_cleanup_nano', 0.04, 'succeeded')
                RETURNING id
                """,
                (ap_id, asset_id, pre_job_id),
            ).fetchone()["id"]
        )
        variant_id = int(
            conn.execute(
                """
                INSERT INTO asset_variants (
                    asset_id, variant_type, approval_id, usage_ledger_id, model_id,
                    rel_path, format, width, height, byte_size, sha256, status
                )
                VALUES (?, 'generative_cleanup', ?, ?, 'gemini-nano-banana-3',
                        'variants/pre_v9.png', 'png', 1024, 768, 123456, 'abc123', 'accepted')
                RETURNING id
                """,
                (asset_id, ap_id, ledger_id),
            ).fetchone()["id"]
        )
        conn.execute("COMMIT")

        # Upgrade 0008 -> 0009
        (migs_dir / "0009_sprint2c_frontier_features.sql").write_text(
            (real_migs / "0009_sprint2c_frontier_features.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [9]
        assert r2.current_version == 9
        assert r2.backup_path is not None and r2.backup_path.is_file()

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 9

        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # Pre-existing rows survived with exact defaults
        assert (
            conn.execute("SELECT entity_type FROM people WHERE id = ?", (person_id,)).fetchone()[
                "entity_type"
            ]
            == "person"
        )
        assert (
            conn.execute(
                "SELECT entity_type FROM face_detections WHERE id = ?", (face_id,)
            ).fetchone()["entity_type"]
            == "person"
        )
        assert (
            conn.execute(
                "SELECT entity_type FROM face_clusters WHERE id = ?", (cluster_id,)
            ).fetchone()["entity_type"]
            == "person"
        )
        v_row = conn.execute(
            "SELECT reference_face_ids_json, is_ai_generated FROM asset_variants WHERE id = ?",
            (variant_id,),
        ).fetchone()
        assert v_row["reference_face_ids_json"] is None
        assert int(v_row["is_ai_generated"]) == 1

        lib_row = conn.execute(
            "SELECT is_inbox, settle_seconds FROM libraries WHERE id = ?", (lib_id,)
        ).fetchone()
        assert int(lib_row["is_inbox"]) == 0
        assert int(lib_row["settle_seconds"]) == 5

        assert (
            conn.execute("SELECT status FROM jobs WHERE id = ?", (pre_job_id,)).fetchone()["status"]
            == "succeeded"
        )

        # Append-only triggers on ai_usage_ledger still active
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(
                "UPDATE ai_usage_ledger SET estimated_cost_usd = 0.0 WHERE id = ?", (ledger_id,)
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

        # Sprint 2C default settings seeded
        assert settings_q.get_setting(conn, "pet_reid_enabled") == "true"
        assert settings_q.get_setting(conn, "likeness_refs_default") == "true"
        assert settings_q.get_setting(conn, "xmp_ai_provenance") == "true"

        # New pet_detect job_type accepted on face_cpu lane
        conn.execute("BEGIN IMMEDIATE")
        j_pet, created = jobs_q.enqueue_job(
            conn,
            lane="face_cpu",
            job_type="pet_detect",
            dedupe_key=f"pet_detect:{asset_id}",
            asset_id=asset_id,
        )
        conn.execute("COMMIT")
        assert created and j_pet > 0

        # CHECK constraints reject invalid entity_type / job_type
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO people (display_name, sort_name, entity_type) VALUES ('X', 'x', 'alien')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO jobs (lane, job_type, dedupe_key) VALUES ('face_cpu', 'bogus_job', 'bad:1')"
            )
    finally:
        conn.close()


def test_likeness_references_selection_and_cloud_propagation(tmp_path: Path) -> None:
    """select_likeness_references picks sharpest non-blinking age-matched crops & feeds cloud estimate/approval/variant."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    data_dir = tmp_path / "data"
    set_secret(GEMINI_API_KEY_NAME, "AIza-test-secret-key-9999", data_dir=data_dir, use_keyring=False)

    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Family", root_path=str(tmp_path / "photos"))
            )
            alice = faces_q.create_person(conn, "Alice")
            bob = faces_q.create_person(conn, "Bob")

            # Target group photo taken in 2025 where Alice blinked
            target_asset = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/group_blink.jpg",
                captured_at="2025-08-10T12:00:00.000Z",
                year=2025,
                month=8,
                day=10,
                has_faces=1,
            )
            f_target_alice = faces_q.upsert_face_detection(
                conn,
                asset_id=target_asset,
                bbox_x=0.1,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.98,
                quality_score=0.85,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.12,
                eye_sharpness=200.0,
                is_blinking=True,
            )
            faces_q.assign_face(conn, f_target_alice, person_id=alice.id)

            f_target_bob = faces_q.upsert_face_detection(
                conn,
                asset_id=target_asset,
                bbox_x=0.5,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.97,
                quality_score=0.82,
                embedding_f32=_unit_vec(512, 20),
                ear_min=0.31,
                eye_sharpness=140.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_target_bob, person_id=bob.id)

            # Candidate crops for Alice:
            # 1) Blinking 2025 photo with huge eye_sharpness -> MUST BE EXCLUDED
            a_blink = _insert_asset(conn, lib.id, rel_path="2025/alice_blink.jpg", year=2025)
            f_a_blink = faces_q.upsert_face_detection(
                conn,
                asset_id=a_blink,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.99,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.15,
                eye_sharpness=500.0,
                is_blinking=True,
            )
            faces_q.assign_face(conn, f_a_blink, person_id=alice.id)

            # 2) Low-EAR 2025 photo (is_blinking flag false, but ear_min=0.16 < 0.20) -> EXCLUDED
            a_low_ear = _insert_asset(conn, lib.id, rel_path="2025/alice_squint.jpg", year=2025)
            f_a_low_ear = faces_q.upsert_face_detection(
                conn,
                asset_id=a_low_ear,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.95,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.16,
                eye_sharpness=450.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_a_low_ear, person_id=alice.id)

            # 3) Distant era 2010 photo with super high sharpness -> loses to 2024/2025 age-matched!
            a_2010 = _insert_asset(
                conn,
                lib.id,
                rel_path="2010/alice_child.jpg",
                captured_at="2010-06-01T12:00:00.000Z",
                year=2010,
                month=6,
                day=1,
            )
            f_a_2010 = faces_q.upsert_face_detection(
                conn,
                asset_id=a_2010,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.98,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.35,
                eye_sharpness=420.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_a_2010, person_id=alice.id)

            # 4) Age-matched 2025 sharpest open eyes -> #1 for Alice
            a_2025_sharp = _insert_asset(conn, lib.id, rel_path="2025/alice_sharp.jpg", year=2025)
            f_a_2025_sharp = faces_q.upsert_face_detection(
                conn,
                asset_id=a_2025_sharp,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.94,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.34,
                eye_sharpness=310.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_a_2025_sharp, person_id=alice.id)

            # 5) Age-matched 2024 sharp open eyes -> #2 for Alice
            a_2024_sharp = _insert_asset(
                conn,
                lib.id,
                rel_path="2024/alice_sharp.jpg",
                captured_at="2024-09-12T12:00:00.000Z",
                year=2024,
                month=9,
                day=12,
            )
            f_a_2024_sharp = faces_q.upsert_face_detection(
                conn,
                asset_id=a_2024_sharp,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.98,
                quality_score=0.91,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.32,
                eye_sharpness=240.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_a_2024_sharp, person_id=alice.id)

            # 6) Age-matched 2025 soft eyes -> #3 for Alice (below 310 & 240, still ahead of 2010)
            a_2025_soft = _insert_asset(conn, lib.id, rel_path="2025/alice_soft.jpg", year=2025)
            f_a_2025_soft = faces_q.upsert_face_detection(
                conn,
                asset_id=a_2025_soft,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.95,
                quality_score=0.75,
                embedding_f32=_unit_vec(512, 10),
                ear_min=0.30,
                eye_sharpness=110.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_a_2025_soft, person_id=alice.id)

            # Candidate crop for Bob (2025 sharp open eyes)
            b_2025_sharp = _insert_asset(conn, lib.id, rel_path="2025/bob_sharp.jpg", year=2025)
            f_b_2025_sharp = faces_q.upsert_face_detection(
                conn,
                asset_id=b_2025_sharp,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.93,
                embedding_f32=_unit_vec(512, 20),
                ear_min=0.33,
                eye_sharpness=275.0,
                is_blinking=False,
            )
            faces_q.assign_face(conn, f_b_2025_sharp, person_id=bob.id)

            # 1. Verify select_likeness_references ranking & round-robin
            refs = faces_q.select_likeness_references(
                conn, [target_asset], max_per_person=3, max_total=4
            )
            ref_ids = [r.face_id for r in refs]
            assert f_a_blink not in ref_ids
            assert f_a_low_ear not in ref_ids
            assert f_a_2010 not in ref_ids
            assert f_target_alice not in ref_ids
            # Round-robin: Alice #1 (2025 sharp), Bob #1 (2025 sharp), Alice #2 (2024 sharp), Alice #3 (2025 soft)
            assert ref_ids == [f_a_2025_sharp, f_b_2025_sharp, f_a_2024_sharp, f_a_2025_soft]
            assert refs[0].person_name == "Alice"
            assert refs[0].crop_url == f"/media/face/{f_a_2025_sharp}"
            assert refs[0].captured_year == 2025
            assert refs[0].eye_sharpness == pytest.approx(310.0)
            assert "same year" in refs[0].reason

            # 2. estimate_cloud_operation populates likeness_references for cloud_cleanup_nano
            est_on = edits_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[target_asset],
                    instruction="Open Alice's eyes naturally",
                    attach_likeness_refs=True,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert len(est_on.likeness_references) == 4
            assert [r.face_id for r in est_on.likeness_references] == [
                f_a_2025_sharp,
                f_b_2025_sharp,
                f_a_2024_sharp,
                f_a_2025_soft,
            ]

            # Opt-out attach_likeness_refs=False returns empty references
            est_off = edits_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[target_asset],
                    attach_likeness_refs=False,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est_off.likeness_references == []
            assert est_on.estimated_input_tokens > est_off.estimated_input_tokens

            # Explicit reference_face_ids override on cloud_synthesize_best
            est_synth = edits_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_synthesize_best",
                    asset_ids=[target_asset, a_2025_sharp],
                    base_asset_id=target_asset,
                    attach_likeness_refs=True,
                    reference_face_ids=[f_a_2025_sharp, f_b_2025_sharp],
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert [r.face_id for r in est_synth.likeness_references] == [
                f_a_2025_sharp,
                f_b_2025_sharp,
            ]

            # 3. create_cloud_approval_and_job propagates reference_face_ids into job payload
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[target_asset],
                    instruction="Open Alice's eyes naturally",
                    attach_likeness_refs=True,
                    reference_face_ids=[f_a_2025_sharp, f_a_2024_sharp],
                    user_confirmed=True,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            job_row = conn.execute(
                "SELECT payload_json FROM jobs WHERE id = ?", (approval.job_id,)
            ).fetchone()
            payload = json.loads(str(job_row["payload_json"]))
            assert payload["attach_likeness_refs"] is True
            assert payload["reference_face_ids"] == [f_a_2025_sharp, f_a_2024_sharp]

            # 4. create_asset_variant stores reference_face_ids & is_ai_generated
            ai_var = edits_q.create_asset_variant(
                conn,
                asset_id=target_asset,
                variant_type="generative_cleanup",
                approval_id=approval.approval_id,
                model_id="gemini-nano-banana-3",
                prompt_text="Open Alice's eyes naturally",
                rel_path="variants/alice_fixed.png",
                width=2048,
                height=1365,
                byte_size=456789,
                sha256="deadbeef1",
                reference_face_ids=[f_a_2025_sharp, f_a_2024_sharp],
                is_ai_generated=True,
            )
            assert ai_var.reference_face_ids == [f_a_2025_sharp, f_a_2024_sharp]
            assert ai_var.is_ai_generated is True

            fetched_var = edits_q.get_asset_variant(conn, ai_var.id)
            assert fetched_var is not None
            assert fetched_var.reference_face_ids == [f_a_2025_sharp, f_a_2024_sharp]
            assert fetched_var.is_ai_generated is True

            non_ai_var = edits_q.create_asset_variant(
                conn,
                asset_id=target_asset,
                variant_type="rendered_export",
                rel_path="variants/manual_export.jpg",
                fmt="jpeg",
                width=2048,
                height=1365,
                byte_size=234567,
                sha256="deadbeef2",
                is_ai_generated=False,
                is_active=False,
            )
            assert non_ai_var.reference_face_ids == []
            assert non_ai_var.is_ai_generated is False
    finally:
        db.close()


def test_darkroom_briefing_and_accepted_edit_samples(tmp_path: Path) -> None:
    """get_darkroom_briefing surfaces burst keepers, archival rescues, OTD & counts; list_accepted_edit_samples joins embeddings."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "lib"))
            )

            # 1. Burst group with 3 frames & best_asset_id
            bg_id = int(
                conn.execute(
                    """
                    INSERT INTO burst_groups (
                        library_id, started_at_utc, ended_at_utc, frame_count
                    )
                    VALUES (?, '2026-07-19T10:00:00.000Z', '2026-07-19T10:00:02.000Z', 3)
                    RETURNING id
                    """,
                    (lib.id,),
                ).fetchone()["id"]
            )
            b1 = _insert_asset(
                conn,
                lib.id,
                rel_path="2026/burst_1.jpg",
                captured_at="2026-07-19T10:00:00.000Z",
                year=2026,
                month=7,
                day=19,
                burst_group_id=bg_id,
                sharpness_score=110.0,
            )
            b2 = _insert_asset(
                conn,
                lib.id,
                rel_path="2026/burst_2.jpg",
                captured_at="2026-07-19T10:00:01.000Z",
                year=2026,
                month=7,
                day=19,
                burst_group_id=bg_id,
                sharpness_score=295.0,
            )
            conn.execute(
                "UPDATE burst_groups SET best_asset_id = ?, representative_asset_id = ? WHERE id = ?",
                (b2, b1, bg_id),
            )

            # 2. Archival rescue candidates:
            #    - 2006 scan with face (eligible)
            #    - 2018 low-res 1200px picked photo (eligible)
            #    - 2004 rejected photo (excluded)
            #    - 2025 high-res 4000px picked photo (excluded)
            #    - 2005 faceless unrated unpicked photo (excluded)
            a_old_face = _insert_asset(
                conn,
                lib.id,
                rel_path="2006/family_scan.jpg",
                width=2200,
                height=1600,
                captured_at="2006-07-20T14:00:00.000Z",
                year=2006,
                month=7,
                day=20,
                has_faces=1,
            )
            a_lowres_pick = _insert_asset(
                conn,
                lib.id,
                rel_path="2018/lowres_pick.jpg",
                width=1200,
                height=800,
                captured_at="2018-07-20T18:00:00.000Z",
                year=2018,
                month=7,
                day=20,
                flag="pick",
                rating=4,
            )
            _insert_asset(
                conn,
                lib.id,
                rel_path="2004/rejected_old.jpg",
                width=1024,
                height=768,
                captured_at="2004-05-01T10:00:00.000Z",
                year=2004,
                month=5,
                day=1,
                flag="reject",
                has_faces=1,
            )
            a_modern = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/modern_sharp.jpg",
                width=4000,
                height=3000,
                captured_at="2025-01-15T10:00:00.000Z",
                year=2025,
                month=1,
                day=15,
                flag="pick",
                rating=5,
                has_faces=1,
            )
            _insert_asset(
                conn,
                lib.id,
                rel_path="2005/unrated_landscape.jpg",
                width=1280,
                height=960,
                captured_at="2005-03-01T10:00:00.000Z",
                year=2005,
                month=3,
                day=1,
            )

            # 3. Duplicate pairs forming 2 connected components: {b1, b2, a_modern} and {a_old_face, a_lowres_pick}
            conn.execute(
                """
                INSERT INTO asset_pairs (pair_type, primary_asset_id, secondary_asset_id, distance, status, resolved_state)
                VALUES
                    ('near_duplicate', ?, ?, 0.05, 'active', 'unresolved'),
                    ('near_duplicate', ?, ?, 0.06, 'active', 'unresolved'),
                    ('exact_duplicate', ?, ?, 0.0, 'active', 'unresolved')
                """,
                (b1, b2, b2, a_modern, a_old_face, a_lowres_pick),
            )

            # 4. One active unnamed cluster + one ignored cluster
            c_open = int(
                conn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, face_count, status)
                    VALUES ('chinese_whispers', 1, 'unreviewed')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            c_ignored = int(
                conn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, face_count, status)
                    VALUES ('chinese_whispers', 1, 'ignored')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            f_unassigned = faces_q.upsert_face_detection(
                conn,
                asset_id=a_old_face,
                bbox_x=0.3,
                bbox_y=0.3,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.95,
                quality_score=0.88,
                embedding_f32=_unit_vec(512, 5),
            )
            conn.execute(
                "UPDATE face_detections SET cluster_id = ? WHERE id = ?",
                (c_open, f_unassigned),
            )
            assert c_ignored > 0

            briefing = bt_q.get_darkroom_briefing(
                conn, now_utc=datetime(2026, 7, 20, 12, 0, tzinfo=UTC)
            )
            assert isinstance(briefing, DarkroomBriefingResponse)
            assert [a.id for a in briefing.recent_burst_keepers] == [b2]
            assert [a.id for a in briefing.archival_rescue_candidates] == [
                a_lowres_pick,
                a_old_face,
            ]
            assert briefing.on_this_day_count == 2
            assert {a.id for a in briefing.on_this_day_preview} == {a_lowres_pick, a_old_face}
            assert briefing.pending_duplicate_groups == 2
            assert briefing.unnamed_clusters == 1
            assert briefing.total_assets == 7

            # 5. Taste learning samples: save 2 active stacks + 1 reverted stack, attach embeddings & camera metadata
            edits_q.save_edit_stack(
                conn,
                a_modern,
                ParametricRecipe(
                    exposure_ev=0.35,
                    highlights=-20.0,
                    shadows=18.0,
                    lut_id="film_portra_subtle",
                    lut_strength=0.45,
                ),
                source="user",
            )
            edits_q.save_edit_stack(
                conn,
                b2,
                ParametricRecipe(exposure_ev=-0.15, contrast=12.0, vibrance=10.0),
                source="user",
            )
            # Reverted stack must NOT appear
            edits_q.save_edit_stack(
                conn,
                b1,
                ParametricRecipe(exposure_ev=1.2),
                source="user",
            )
            edits_q.revert_edit_stack(conn, b1, version=None)

            vs_q.upsert_image_embedding(
                conn,
                asset_id=a_modern,
                model_id="mobileclip2-s2",
                vector_bytes=_unit_vec(512, 77),
                captured_year=2025,
                library_id=lib.id,
            )
            conn.execute(
                """
                INSERT INTO asset_metadata (
                    asset_id, camera_make, camera_model, lens_model, iso,
                    focal_length_mm, aperture_fnumber, raw_exif_json, extractor_version
                )
                VALUES (?, 'FUJIFILM', 'X-T5', 'XF 35mm F1.4', 400, 35.0, 2.0, '{}', 'v1')
                """,
                (a_modern,),
            )

            samples = bt_q.list_accepted_edit_samples(conn, limit=50)
            sample_by_asset = {s["asset_id"]: s for s in samples}
            assert set(sample_by_asset.keys()) == {a_modern, b2}
            assert b1 not in sample_by_asset

            modern_s = sample_by_asset[a_modern]
            assert isinstance(modern_s["recipe"], ParametricRecipe)
            assert modern_s["recipe"].exposure_ev == pytest.approx(0.35)
            assert modern_s["recipe"].lut_id == "film_portra_subtle"
            assert modern_s["embedding"] is not None
            assert modern_s["embedding"].shape == (512,)
            assert modern_s["camera_make"] == "FUJIFILM"
            assert modern_s["camera_model"] == "X-T5"
            assert modern_s["iso"] == 400
            assert sample_by_asset[b2]["embedding"] is None
    finally:
        db.close()


def test_pet_entity_type_lifecycle_and_strict_isolation(tmp_path: Path) -> None:
    """Pets (entity_type='pet') support full create/filter/name/match/merge/split/undo isolated from 'person'."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Pets", root_path=str(tmp_path / "pets"))
            )
            a1 = _insert_asset(conn, lib.id, rel_path="2025/biscuit_1.jpg")
            a2 = _insert_asset(conn, lib.id, rel_path="2025/biscuit_2.jpg")
            a3 = _insert_asset(conn, lib.id, rel_path="2025/human_1.jpg")

            # Deliberately use the EXACT SAME 512-d unit vector for human & pet to prove strict isolation!
            shared_vec = _unit_vec(512, 42)

            alice = faces_q.create_person(conn, "Alice", entity_type="person")
            biscuit = faces_q.create_person(conn, "Biscuit", entity_type="pet")
            assert alice.entity_type == "person"
            assert biscuit.entity_type == "pet"

            f_human_seed = faces_q.upsert_face_detection(
                conn,
                asset_id=a3,
                bbox_x=0.1,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.99,
                quality_score=0.92,
                embedding_f32=shared_vec,
                entity_type="person",
            )
            faces_q.assign_face(conn, f_human_seed, person_id=alice.id)

            f_pet_seed = faces_q.upsert_face_detection(
                conn,
                asset_id=a1,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.3,
                bbox_h=0.3,
                landmarks_5pt=[],
                det_score=0.96,
                quality_score=0.90,
                embedding_f32=shared_vec,
                entity_type="pet",
            )
            faces_q.assign_face(conn, f_pet_seed, person_id=biscuit.id)

            # Matching a new pet face with the exact same vector MUST match Biscuit, NEVER Alice
            f_pet_probe = faces_q.upsert_face_detection(
                conn,
                asset_id=a2,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.3,
                bbox_h=0.3,
                landmarks_5pt=[],
                det_score=0.95,
                quality_score=0.88,
                embedding_f32=shared_vec,
                entity_type="pet",
            )
            match_pet = faces_q.match_face_to_people(conn, f_pet_probe)
            assert match_pet["state"] == "auto_assigned"
            assert match_pet["person_id"] == biscuit.id

            # Matching a new human face with the exact same vector MUST match Alice, NEVER Biscuit
            f_human_probe = faces_q.upsert_face_detection(
                conn,
                asset_id=a2,
                bbox_x=0.6,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.98,
                quality_score=0.91,
                embedding_f32=shared_vec,
                entity_type="person",
            )
            match_human = faces_q.match_face_to_people(conn, f_human_probe)
            assert match_human["state"] == "auto_assigned"
            assert match_human["person_id"] == alice.id

            # Overview filtering isolates people vs pets
            pet_cluster_id = int(
                conn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, face_count, status, entity_type)
                    VALUES ('chinese_whispers', 1, 'unreviewed', 'pet')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            f_pet_cluster = faces_q.upsert_face_detection(
                conn,
                asset_id=a2,
                bbox_x=0.4,
                bbox_y=0.5,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[],
                det_score=0.94,
                quality_score=0.85,
                embedding_f32=_unit_vec(512, 99),
                entity_type="pet",
            )
            conn.execute(
                "UPDATE face_detections SET cluster_id = ? WHERE id = ?",
                (pet_cluster_id, f_pet_cluster),
            )

            ov_pets = faces_q.list_people_overview(conn, entity_type="pet")
            assert [p.name for p in ov_pets.people] == ["Biscuit"]
            assert [c.id for c in ov_pets.clusters] == [pet_cluster_id]
            assert ov_pets.clusters[0].entity_type == "pet"
            assert ov_pets.stats.named_people == 1
            assert ov_pets.stats.unnamed_clusters == 1

            ov_people = faces_q.list_people_overview(conn, entity_type="person")
            assert [p.name for p in ov_people.people] == ["Alice"]
            assert ov_people.clusters == []

            ov_all = faces_q.list_people_overview(conn)
            assert {p.name for p in ov_all.people} == {"Alice", "Biscuit"}

            # get_person_detail preserves entity_type='pet'
            detail = faces_q.get_person_detail(conn, biscuit.id)
            assert detail is not None
            assert detail.entity_type == "pet"
            assert all(f.entity_type == "pet" for f in detail.recent_faces)

            # Name pet cluster -> creates pet entity, then undo cleanly
            named = faces_q.name_cluster(conn, pet_cluster_id, name="Mochi")
            mochi = named["person"]
            assert mochi.entity_type == "pet"

            # Cross-entity assign and merge are strictly rejected
            with pytest.raises(ValueError, match="Entity type mismatch"):
                faces_q.assign_face(conn, f_pet_cluster, person_id=alice.id)
            with pytest.raises(ValueError, match="Cannot merge entity_type"):
                faces_q.merge_people(conn, [mochi.id], alice.id)

            # Merge two pets -> succeeds, then undo restores both pets
            merged = faces_q.merge_people(conn, [mochi.id], biscuit.id)
            assert merged["target_person"].entity_type == "pet"
            undo_merge = faces_q.undo_last_face_action(conn, batch_uuid=merged["batch_uuid"])
            assert undo_merge.action_type == "merge_people"
            assert faces_q.get_person_detail(conn, mochi.id) is not None

            # Split pet face -> new entity inherits entity_type='pet'
            split_res = faces_q.split_person_faces(
                conn, biscuit.id, [f_pet_probe], new_person_name="Biscuit Jr"
            )
            assert split_res["new_person"] is not None
            assert split_res["new_person"].entity_type == "pet"

            # Undo split + undo name_cluster
            faces_q.undo_last_face_action(conn, batch_uuid=split_res["batch_uuid"])
            undo_name = faces_q.undo_last_face_action(conn, batch_uuid=named["batch_uuid"])
            assert undo_name.action_type == "name_cluster"
            ov_pets_after = faces_q.list_people_overview(conn, entity_type="pet")
            assert [p.name for p in ov_pets_after.people] == ["Biscuit"]
            assert [c.id for c in ov_pets_after.clusters] == [pet_cluster_id]
    finally:
        db.close()


def test_libraries_inbox_tailscale_bearer_token_and_dtos(tmp_path: Path) -> None:
    """Syncthing inbox CRUD, Tailscale bearer token generation/rotation, and Sprint 2C DTO contracts."""
    db = Database(tmp_path / "catalog.db")
    db.migrate()
    data_dir = tmp_path / "data"
    try:
        with db.write_tx() as conn:
            inbox_dir = tmp_path / "syncthing_inbox"
            archive_dir = tmp_path / "archive"
            inbox_dir.mkdir()
            archive_dir.mkdir()

            lib_inbox = libs_q.create_library(
                conn,
                LibraryCreate(
                    name="Phone Inbox",
                    root_path=str(inbox_dir),
                    include_videos=True,
                    is_inbox=True,
                    settle_seconds=12,
                ),
            )
            assert lib_inbox.is_inbox is True
            assert lib_inbox.settle_seconds == 12

            lib_archive = libs_q.create_library(
                conn,
                LibraryCreate(name="Main Archive", root_path=str(archive_dir)),
            )
            assert lib_archive.is_inbox is False
            assert lib_archive.settle_seconds == 5

            assert [lib.id for lib in libs_q.list_inbox_libraries(conn)] == [lib_inbox.id]

            updated = libs_q.update_library(
                conn,
                lib_archive.id,
                LibraryUpdate(
                    name="Main Archive + Drop",
                    is_inbox=True,
                    settle_seconds=8,
                    allow_in_place_xmp=True,
                ),
            )
            assert updated is not None
            assert updated.name == "Main Archive + Drop"
            assert updated.is_inbox is True
            assert updated.settle_seconds == 8
            assert updated.allow_in_place_xmp is True
            assert len(libs_q.list_inbox_libraries(conn)) == 2

            # Non-existent library returns None
            assert libs_q.update_library(conn, 999999, LibraryUpdate(is_inbox=False)) is None

            # Settings export excludes tailscale_bearer_token
            exported = settings_q.export_non_secret_settings(conn)
            assert TAILSCALE_AUTH_TOKEN_NAME in exported.excluded_secrets

        # Tailscale bearer token lifecycle (0600 fallback file, no keyring required)
        t1 = ensure_or_rotate_bearer_token(data_dir=data_dir, use_keyring=False)
        assert isinstance(t1, str) and len(t1) >= 40
        t2 = ensure_or_rotate_bearer_token(rotate=False, data_dir=data_dir, use_keyring=False)
        assert t2 == t1

        t3 = ensure_or_rotate_bearer_token(rotate=True, data_dir=data_dir, use_keyring=False)
        assert t3 != t1 and len(t3) >= 40

        status = get_secret_status(TAILSCALE_AUTH_TOKEN_NAME, data_dir=data_dir, use_keyring=False)
        assert status.configured is True
        assert status.hint == f"...{t3[-4:]}"
        assert t3 not in (status.hint or "")

        secrets_file = data_dir / "secrets.json"
        assert secrets_file.is_file()
        assert stat.S_IMODE(secrets_file.stat().st_mode) == 0o600

        # Validate remaining Sprint 2C DTO contracts
        tp = TasteProfileResponse(
            edit_count=12,
            ready=True,
            median_recipe=ParametricRecipe(exposure_ev=0.15, shadows=14.0),
            style_summary="Warm restrained contrast",
            top_luts=[{"lut_id": "film_portra_subtle", "count": 5}],
        )
        assert tp.min_edits_recommended == 3
        req = TastePredictRequest(locked_sliders=["exposure_ev"])
        assert req.locked_sliders == ["exposure_ev"]
        pred = TastePredictResponse(
            asset_id=1,
            recipe=ParametricRecipe(shadows=12.0),
            confidence=0.84,
            reference_asset_ids=[10, 11],
            explanation="Matched 2 similar backlit portraits",
        )
        assert pred.confidence == pytest.approx(0.84)

        gal_req = StaticGalleryExportRequest(title="Iceland 2026", password="secret")
        assert gal_req.max_long_edge == 1920
        gal_res = StaticGalleryExportResult(
            collection_id=7,
            output_dir="/tmp/gallery",
            index_html_path="/tmp/gallery/index.html",
            asset_count=24,
            encrypted=True,
            total_bytes=4_500_000,
        )
        assert gal_res.encrypted is True

        assert PersonCreateRequest(name="Mochi", entity_type="pet").entity_type == "pet"
        assert ClusterNameRequest(name="Mochi", entity_type="pet").entity_type == "pet"
        assert FaceAssignRequest(new_person_name="Mochi", entity_type="pet").entity_type == "pet"
        assert (
            LikenessReferenceOut(
                face_id=1,
                person_id=2,
                person_name="Alice",
                crop_url="/media/face/1",
                captured_year=2025,
                eye_sharpness=250.0,
                reason="Confirmed likeness",
            ).face_id
            == 1
        )
    finally:
        db.close()
