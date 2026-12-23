"""Milestone 4 database tests: migration 0004, parametric recipes, edits/variants & 5-layer cloud guardrails."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    CloudApproveRequest,
    CloudEstimateRequest,
    LibraryCreate,
    ParametricRecipe,
    clamp_ai_parametric_recipe,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret


def _make_m4_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "catalog.db")
    res = db.migrate()
    assert {1, 2, 3, 4}.issubset(set(res.applied_versions))
    assert res.current_version >= 4
    return db


def _insert_asset(conn: sqlite3.Connection, lib_id: int, rel_path: str = "2024/IMG_001.jpg") -> int:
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
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 250000, 1700000000000000000,
                4000, 3000, 1.3333, '2024-06-15T12:00:00.000Z', 2024, 6, 15)
        RETURNING id
        """,
        (lib_id, rel_path, dir_path, filename, stem, ext.lower()),
    )
    return int(cur.fetchone()["id"])


def test_migration_0004_upgrade_backup_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    for name in (
        "0001_initial_schema.sql",
        "0002_milestone2_search_org.sql",
        "0003_milestone3_faces.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3]
        assert r1.backup_path is None

        (migs_dir / "0004_milestone4_edits_cloud.sql").write_text(
            (real_migs / "0004_milestone4_edits_cloud.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [4]
        assert r2.current_version == 4
        assert r2.backup_path is not None and r2.backup_path.is_file()

        prop_cols = {r["name"] for r in conn.execute("PRAGMA table_info(edit_proposals)").fetchall()}
        assert {"target_bbox_json", "cleanup_instruction"}.issubset(prop_cols)
        stack_cols = {r["name"] for r in conn.execute("PRAGMA table_info(asset_edit_stacks)").fetchall()}
        assert {"source", "note"}.issubset(stack_cols)
        var_cols = {r["name"] for r in conn.execute("PRAGMA table_info(asset_variants)").fetchall()}
        assert {"prompt_text", "is_active"}.issubset(var_cols)

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 4
    finally:
        conn.close()


def test_parametric_recipe_validation_and_ai_clamping() -> None:
    # Out-of-bounds crop or exposure rejected
    with pytest.raises(ValidationError):
        ParametricRecipe(crop_x=0.8, crop_w=0.5)
    with pytest.raises(ValidationError):
        ParametricRecipe(exposure_ev=6.0)

    extreme = ParametricRecipe(
        straighten_deg=25.0,
        exposure_ev=3.5,
        contrast=80.0,
        highlights=-90.0,
        shadows=95.0,
        vibrance=75.0,
        saturation=-80.0,
        temp_shift=60.0,
        tint=-50.0,
    )
    clamped = clamp_ai_parametric_recipe(extreme)
    assert clamped.straighten_deg == 10.0
    assert clamped.exposure_ev == 1.5
    assert clamped.contrast == 35.0
    assert clamped.highlights == -50.0
    assert clamped.shadows == 50.0
    assert clamped.vibrance == 35.0
    assert clamped.saturation == -35.0
    assert clamped.temp_shift == 35.0
    assert clamped.tint == -25.0


def test_edit_stacks_proposals_variants_and_library_xmp_toggle(tmp_path: Path) -> None:
    db = _make_m4_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Studio", root_path=str(tmp_path / "photos"))
            )
            assert lib.allow_in_place_xmp is False
            lib_upd = libs_q.set_library_allow_in_place_xmp(conn, lib.id, True)
            assert lib_upd is not None and lib_upd.allow_in_place_xmp is True

            aid = _insert_asset(conn, lib.id)

            # Save v1 and v2 stacks
            s1 = ec_q.save_edit_stack(
                conn, aid, ParametricRecipe(exposure_ev=0.5, contrast=10), note="Initial brighten"
            )
            assert s1.version == 1 and s1.is_active is True

            s2 = ec_q.save_edit_stack(
                conn, aid, ParametricRecipe(exposure_ev=0.8, straighten_deg=-1.5), note="Level"
            )
            assert s2.version == 2 and s2.is_active is True

            edits = ec_q.get_asset_edits(conn, aid)
            assert edits.active_stack is not None and edits.active_stack.version == 2
            assert len(edits.stack_history) == 2

            # Revert to v1, then revert to original (None)
            rev1 = ec_q.revert_edit_stack(conn, aid, version=1)
            assert rev1 is not None and rev1.version == 1
            rev_orig = ec_q.revert_edit_stack(conn, aid, version=None)
            assert rev_orig is None
            assert ec_q.get_asset_edits(conn, aid).active_stack is None

            # Create approval + Track 1 parametric proposal -> accept creates active stack v3!
            ap_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('asset', 'cloud_edit_propose', 'gemini-4-neon', 1, ?, 0.01, 0.02, 'approved')
                    RETURNING id
                    """,
                    (f"[{aid}]",),
                ).fetchone()["id"]
            )
            prop = ec_q.create_edit_proposal(
                conn,
                asset_id=aid,
                track="parametric",
                source="gemini",
                approval_id=ap_id,
                title="Lift backlit shadows",
                rationale="Subject face is underexposed by ~0.6 EV.",
                recipe=clamp_ai_parametric_recipe(ParametricRecipe(exposure_ev=0.6, shadows=30)),
            )
            res = ec_q.update_edit_proposal_status(conn, prop.id, "accepted")
            assert res["proposal"].status == "accepted"
            assert res["active_stack"] is not None
            assert res["active_stack"].version == 3
            assert res["active_stack"].base_proposal_id == prop.id

            # Create generative variant -> hydrated on AssetDetail
            var = ec_q.create_asset_variant(
                conn,
                asset_id=aid,
                variant_type="generative_cleanup",
                approval_id=ap_id,
                model_id="gemini-nano-banana-3",
                prompt_text="Remove power lines in upper sky",
                rel_path=f"ab/{aid}/v1.png",
                width=2048,
                height=1536,
                byte_size=1_500_000,
                sha256="a" * 64,
            )
            assert var.variant_url == f"/media/variant/{var.id}"
            detail = assets_q.get_asset_detail(conn, aid)
            assert detail is not None
            assert detail.active_edit_stack is not None and detail.active_edit_stack.version == 3
            assert len(detail.variants) == 1 and detail.variants[0].id == var.id
            assert len(detail.edit_proposals) == 1
    finally:
        db.close()


def test_five_layer_cloud_guardrails_and_append_only_ledger(tmp_path: Path) -> None:
    db = _make_m4_db(tmp_path)
    data_dir = tmp_path / "data"
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            a1 = _insert_asset(conn, lib.id, "2024/A1.jpg")
            a2 = _insert_asset(conn, lib.id, "2024/A2.jpg")

            # Layer 4 DB CHECK: cloud_optin job WITHOUT approval_id MUST raise IntegrityError
            with pytest.raises(sqlite3.IntegrityError):
                jobs_q.enqueue_job(
                    conn,
                    lane="cloud_optin",
                    job_type="cloud_cleanup_nano",
                    dedupe_key="cloud:illegal_no_approval",
                    approval_id=None,
                )

            # Layer 1 & 2: Missing API key refuses approval
            req = CloudApproveRequest(
                operation_type="cloud_cleanup_nano",
                asset_ids=[a1],
                output_resolution="2K",
                instruction="Remove trash bin",
                user_confirmed=True,
            )
            with pytest.raises(ec_q.CloudGuardrailError) as exc_key:
                ec_q.create_cloud_approval_and_job(
                    conn, req, data_dir=data_dir, use_keyring=False
                )
            assert exc_key.value.code == "CLOUD_API_KEY_MISSING"

            # Configure key via write-only secrets store
            set_secret(GEMINI_API_KEY_NAME, "AIzaTestKeyForM49988", data_dir=data_dir, use_keyring=False)

            # Estimator verifies verified 2026 Nano Banana 3 2K pricing ($0.0504 + input/output text)
            est = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[a1],
                    output_resolution="2K",
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est.model_id == "gemini-nano-banana-3"
            assert est.proxy_tier == "loupe_2560"
            assert est.max_proxy_long_edge == 2560
            assert est.exif_stripped is True
            assert est.estimated_cost_usd > 0.0504

            # Offline mode blocks approval
            settings_q.patch_settings(conn, {"offline_mode": "true"})
            with pytest.raises(ec_q.CloudGuardrailError) as exc_off:
                ec_q.create_cloud_approval_and_job(
                    conn, req, data_dir=data_dir, use_keyring=False
                )
            assert exc_off.value.code == "CLOUD_OFFLINE"

            # Re-enable online mode, set tight budget ($0.02) -> budget exceeded blocks approval
            settings_q.patch_settings(
                conn, {"offline_mode": "false", "cloud_monthly_budget_usd": "0.02"}
            )
            with pytest.raises(ec_q.CloudGuardrailError) as exc_bud:
                ec_q.create_cloud_approval_and_job(
                    conn, req, data_dir=data_dir, use_keyring=False
                )
            assert exc_bud.value.code == "CLOUD_BUDGET_EXCEEDED"

            # Unconfirmed user_confirmed=False blocks approval
            settings_q.patch_settings(conn, {"cloud_monthly_budget_usd": "25.0"})
            with pytest.raises(ec_q.CloudGuardrailError) as exc_conf:
                ec_q.create_cloud_approval_and_job(
                    conn,
                    req.model_copy(update={"user_confirmed": False}),
                    data_dir=data_dir,
                    use_keyring=False,
                )
            assert exc_conf.value.code == "CLOUD_NOT_CONFIRMED"

            # Valid approval succeeds & enqueues cloud_optin job with 30-min TTL
            now = datetime(2026, 12, 18, 15, 0, 0, tzinfo=UTC)
            approved = ec_q.create_cloud_approval_and_job(
                conn, req, data_dir=data_dir, use_keyring=False, now_utc=now
            )
            assert approved.approval_id > 0
            assert approved.job_id > 0

            # Worker-side validate_cloud_approval:
            ok, reason, ap_dict = ec_q.validate_cloud_approval(
                conn, approved.approval_id, [a1], now_utc=now + timedelta(minutes=5)
            )
            assert ok is True and reason is None and ap_dict is not None

            # Unapproved asset_id (a2 not in allowlist [a1]) -> hard refused!
            ok_unap, reason_unap, _ = ec_q.validate_cloud_approval(
                conn, approved.approval_id, [a2], now_utc=now + timedelta(minutes=5)
            )
            assert ok_unap is False and reason_unap == "blocked_unapproved"

            # Expired approval (+31 minutes > 30 min TTL) -> hard refused!
            ok_exp, reason_exp, _ = ec_q.validate_cloud_approval(
                conn, approved.approval_id, [a1], now_utc=now + timedelta(minutes=31)
            )
            assert ok_exp is False and reason_exp == "blocked_unapproved"

            # Append-only ledger: insert succeeded + blocked_unapproved, verify UPDATE & DELETE abort!
            lid1 = ec_q.record_ai_usage(
                conn,
                approval_id=approved.approval_id,
                asset_id=a1,
                job_id=approved.job_id,
                provider="gemini",
                model_id="gemini-nano-banana-3",
                operation_type="cloud_cleanup_nano",
                proxy_width=2560,
                proxy_height=1920,
                proxy_bytes=420_000,
                input_tokens=2240,
                output_tokens=200,
                image_tokens=1680,
                estimated_cost_usd=0.055,
                status="succeeded",
            )
            lid2 = ec_q.record_ai_usage(
                conn,
                approval_id=None,
                asset_id=a2,
                provider="gemini",
                model_id="gemini-4-neon",
                operation_type="cloud_edit_propose",
                estimated_cost_usd=0.0,
                status="blocked_unapproved",
                error_message="Missing approval",
            )
            assert lid2 > lid1

            with pytest.raises(sqlite3.IntegrityError, match="ai_usage_ledger is append-only"):
                conn.execute("UPDATE ai_usage_ledger SET status = 'failed' WHERE id = ?", (lid1,))
            with pytest.raises(sqlite3.IntegrityError, match="ai_usage_ledger is append-only"):
                conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (lid1,))

            summary = ec_q.get_cloud_spend_summary(conn)
            assert summary.monthly_spent_usd == pytest.approx(0.055, abs=1e-6)
            assert summary.total_calls == 2
            assert summary.blocked_calls == 1
            assert len(summary.entries) == 2
    finally:
        db.close()


def test_nano_banana_defaults_to_4k_resolution_and_loupe_proxy_tier(tmp_path: Path) -> None:
    """Both cloud_cleanup_nano and cloud_synthesize_best default to 4K + loupe_2560 while keeping 1K/2K selectable."""
    import json

    db = _make_m4_db(tmp_path)
    data_dir = tmp_path / "data"
    try:
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaTestKeyFor4KDefault9988",
            data_dir=data_dir,
            use_keyring=False,
        )
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            a1 = _insert_asset(conn, lib.id, "2024/A1.jpg")
            a2 = _insert_asset(conn, lib.id, "2024/A2.jpg")
            settings_q.patch_settings(
                conn, {"offline_mode": "false", "cloud_monthly_budget_usd": "25.0"}
            )

            # 1. cloud_cleanup_nano defaults to 4K + loupe_2560 when output_resolution is None
            est_cleanup_default = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[a1],
                    instruction="Remove sign",
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est_cleanup_default.proxy_tier == "loupe_2560"
            assert est_cleanup_default.max_proxy_long_edge == 2560
            assert "@ 4K" in est_cleanup_default.pricing_note
            assert est_cleanup_default.estimated_cost_usd > 0.1130

            ap_cleanup = ec_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[a1],
                    instruction="Remove sign",
                    user_confirmed=True,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert ap_cleanup.proxy_tier == "loupe_2560"
            cleanup_payload = json.loads(
                str(
                    conn.execute(
                        "SELECT payload_json FROM jobs WHERE id = ?", (ap_cleanup.job_id,)
                    ).fetchone()["payload_json"]
                )
            )
            assert cleanup_payload["output_resolution"] == "4K"

            # 2. cloud_synthesize_best defaults to 4K + loupe_2560 when output_resolution is None
            est_synth_default = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_synthesize_best",
                    asset_ids=[a1, a2],
                    base_asset_id=a1,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est_synth_default.proxy_tier == "loupe_2560"
            assert est_synth_default.max_proxy_long_edge == 2560
            assert "@ 4K" in est_synth_default.pricing_note
            assert est_synth_default.estimated_cost_usd > 0.1130

            ap_synth = ec_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_synthesize_best",
                    asset_ids=[a1, a2],
                    base_asset_id=a1,
                    user_confirmed=True,
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert ap_synth.proxy_tier == "loupe_2560"
            synth_payload = json.loads(
                str(
                    conn.execute(
                        "SELECT payload_json FROM jobs WHERE id = ?", (ap_synth.job_id,)
                    ).fetchone()["payload_json"]
                )
            )
            assert synth_payload["output_resolution"] == "4K"

            # 3. Explicit 1K and 2K overrides remain selectable and map proxy_tier appropriately
            est_1k = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[a1],
                    output_resolution="1K",
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est_1k.proxy_tier == "vlm_1024"
            assert "@ 1K" in est_1k.pricing_note
            assert 0.0336 < est_1k.estimated_cost_usd < 0.0504

            est_2k = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_synthesize_best",
                    asset_ids=[a1, a2],
                    output_resolution="2K",
                ),
                data_dir=data_dir,
                use_keyring=False,
            )
            assert est_2k.proxy_tier == "loupe_2560"
            assert "@ 2K" in est_2k.pricing_note
            assert 0.0504 < est_2k.estimated_cost_usd < 0.1130
    finally:
        db.close()
