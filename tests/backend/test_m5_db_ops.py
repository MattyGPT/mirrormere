"""Milestone 5 DB & Ops tests: migration 0005, photo books/DPI, zstd backups, health verify, dead-letter & settings portability."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mirrormere.config import BootstrapConfig, get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    CloudApproveRequest,
    CloudEstimateRequest,
    CollectionCreate,
    LibraryCreate,
    PhotoBookCreateRequest,
    PhotoBookUpdateRequest,
    SlotAssignRequest,
    SpreadCreateRequest,
    SpreadUpdateRequest,
)
from mirrormere.ops.backup import (
    create_online_backup,
    get_system_health,
    prune_backups,
    restore_backup_to_path,
    run_idle_maintenance,
    verify_catalog_health,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret


def _make_m5_db(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert {1, 2, 3, 4, 5}.issubset(set(res.applied_versions))
    assert res.current_version >= 5
    return db, cfg


def _insert_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    width: int,
    height: int,
) -> int:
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
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 200000, 1700000000000000000,
                ?, ?, ?, '2025-05-01T12:00:00.000Z', 2025, 5, 1)
        RETURNING id
        """,
        (lib_id, rel_path, dir_path, filename, stem, ext.lower(), width, height, width / height),
    )
    return int(cur.fetchone()["id"])


def test_migration_0005_upgrade_backup_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    for name in (
        "0001_initial_schema.sql",
        "0002_milestone2_search_org.sql",
        "0003_milestone3_faces.sql",
        "0004_milestone4_edits_cloud.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3, 4]
        assert r1.backup_path is None

        (migs_dir / "0005_milestone5_books_ops.sql").write_text(
            (real_migs / "0005_milestone5_books_ops.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [5]
        assert r2.current_version == 5
        assert r2.backup_path is not None and r2.backup_path.is_file()

        pb_cols = {r["name"] for r in conn.execute("PRAGMA table_info(photo_books)").fetchall()}
        assert {"narrative_arc_summary", "min_print_dpi"}.issubset(pb_cols)
        assert settings_q.get_setting(conn, "backup_keep_daily") == "7"
        assert settings_q.get_setting(conn, "backup_keep_weekly") == "4"
        assert settings_q.get_setting(conn, "disk_warn_free_gib") == "20"

        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 5
    finally:
        conn.close()


def test_photo_books_crud_dpi_warnings_reorder_and_cloud_curate_estimate(tmp_path: Path) -> None:
    db, cfg = _make_m5_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            a_low = _insert_asset(conn, lib.id, rel_path="2025/lowres.jpg", width=800, height=600)
            a_high = _insert_asset(conn, lib.id, rel_path="2025/highres.jpg", width=4000, height=3000)

            # Attach VLM colors to a_high to test spread dominant_palette aggregation
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('llama_server', 'qwen/qwen4-35b-a3b', 'vlm_tag')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO vlm_annotations (
                    asset_id, model_config_id, is_active, scene_summary,
                    dominant_colors_json, raw_response_json
                )
                VALUES (?, ?, 1, 'Alpine sunrise', '["#D97B48","#1E2A38"]', '{}')
                """,
                (a_high, mc_id),
            )

            col = col_q.create_collection(conn, CollectionCreate(name="Alps 2025", kind="manual"))
            col_q.add_collection_items(conn, col.id, [a_high, a_low])

            # Create book seeded from collection
            book = books_q.create_photo_book(
                conn,
                PhotoBookCreateRequest(
                    title="Alps Journey",
                    subtitle="Spring 2025",
                    page_width_mm=280.0,
                    page_height_mm=216.0,
                    bleed_mm=3.0,
                    min_print_dpi=240,
                    source_collection_id=col.id,
                ),
            )
            assert book.spread_count == 2  # cover + 1up_full_bleed for 2nd photo
            assert book.source_collection_id == col.id

            # Verify exact <240 DPI warnings:
            # Spread 0 (cover) has a_high (4000x3000 in 286x222mm -> ~343 DPI, no warning)
            # Spread 1 (1up_full_bleed) has a_low (800x600 in 286x222mm -> ~68.6 DPI < 80, warning!)
            cover_slot = book.spreads[0].slots[0]
            assert cover_slot.effective_dpi is not None and cover_slot.effective_dpi >= 240.0
            assert cover_slot.dpi_warning is False
            assert book.spreads[0].dominant_palette == ["#D97B48", "#1E2A38"]

            low_slot = book.spreads[1].slots[0]
            assert low_slot.effective_dpi is not None and low_slot.effective_dpi < 80.0
            assert low_slot.dpi_warning is True
            assert book.spreads[1].has_dpi_warning is True
            assert book.dpi_warning_count == 1

            # Add spread, update spread, reorder spreads
            book2 = books_q.add_spread(
                conn,
                book.id,
                SpreadCreateRequest(template="2up_asymmetric", chapter_title="Day 2"),
            )
            assert book2 is not None and book2.spread_count == 3
            s0_id, s1_id, s2_id = [s.id for s in book2.spreads]

            book3 = books_q.reorder_spreads(conn, book.id, [s0_id, s2_id, s1_id])
            assert book3 is not None
            assert [s.id for s in book3.spreads] == [s0_id, s2_id, s1_id]

            book4 = books_q.update_spread(
                conn, book.id, s2_id, SpreadUpdateRequest(caption="Golden summit")
            )
            assert book4 is not None
            assert book4.spreads[1].caption == "Golden summit"

            # Assign a_high into s2 slot 0 and verify book update + list
            book5 = books_q.upsert_slot(
                conn, book.id, s2_id, SlotAssignRequest(slot_index=0, asset_id=a_high, caption="Hero")
            )
            assert book5 is not None
            assert book5.spreads[1].slots[0].caption == "Hero"

            books_q.update_photo_book(
                conn, book.id, PhotoBookUpdateRequest(narrative_arc_summary="Arrival to summit")
            )
            all_books = books_q.list_photo_books(conn)
            assert len(all_books) == 1 and all_books[0].narrative_arc_summary == "Arrival to summit"

            # Cloud book curation estimate & approval resolves assets from book_id cleanly
            set_secret(GEMINI_API_KEY_NAME, "AIzaBookTestKey1234", data_dir=cfg.data_dir, use_keyring=False)
            est = ec_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_book_curate",
                    book_id=book.id,
                    pseudonymize_people=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert est.proxy_tier == "micro_320"
            assert set(est.asset_ids) == {a_high, a_low}

            ap = ec_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_book_curate",
                    book_id=book.id,
                    pseudonymize_people=True,
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert ap.approval_id > 0

            # Replace book spreads from curation
            curated = books_q.replace_book_spreads_from_curation(
                conn,
                book.id,
                narrative_arc_summary="Curated Alpine Arc",
                spreads_spec=[
                    {"template": "cover", "chapter_title": "Alps", "slots": [{"asset_id": a_high}]},
                    {
                        "template": "2up_asymmetric",
                        "chapter_title": "Trails",
                        "slots": [{"asset_id": a_high, "caption": "Peak"}, {"asset_id": a_low}],
                    },
                ],
                approval_id=ap.approval_id,
            )
            assert curated is not None
            assert curated.narrative_arc_summary == "Curated Alpine Arc"
            assert curated.spread_count == 2
            assert curated.spreads[1].slots[0].caption == "Peak"
    finally:
        db.close()


def test_online_backup_restore_rotation_health_deadletter_and_settings_portability(
    tmp_path: Path,
) -> None:
    db, cfg = _make_m5_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            aid = _insert_asset(conn, lib.id, rel_path="2025/test.jpg", width=3000, height=2000)

            # Register a missing variant and an orphaned proxy on disk to test verify_catalog_health
            ap_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('asset', 'cloud_cleanup_nano', 'gemini-nano-banana-3', 1, ?, 0.04, 0.1, 'approved')
                    RETURNING id
                    """,
                    (f"[{aid}]",),
                ).fetchone()["id"]
            )
            ec_q.create_asset_variant(
                conn,
                asset_id=aid,
                variant_type="generative_cleanup",
                approval_id=ap_id,
                rel_path="aa/missing_file.png",
                width=1024,
                height=768,
                byte_size=1234,
                sha256="b" * 64,
            )

            # Create a dead-letter job and verify list + retry + cancel
            jid, _ = jobs_q.enqueue_job(
                conn, lane="thumbs", job_type="thumb_gen", dedupe_key="dl:test", asset_id=aid, max_attempts=1
            )
            claimed = jobs_q.claim_job(conn, lane="thumbs", worker_id="w1")
            assert claimed is not None and claimed["id"] == jid
            jobs_q.fail_job(conn, job_id=jid, error_code="DECODE_CORRUPT", error_message="bad jpeg")

            dl_jobs = jobs_q.list_dead_letter_jobs(conn)
            assert len(dl_jobs) == 1 and dl_jobs[0].id == jid
            assert jobs_q.retry_dead_letter_job(conn, jid) is True
            assert jobs_q.list_dead_letter_jobs(conn) == []
            assert jobs_q.cancel_job(conn, jid) is True

            # Non-secret settings export/import MUST exclude secrets even if sneaked in
            settings_q.patch_settings(
                conn,
                {
                    "grid_density": "compact",
                    "custom_api_key_leak": "DO_NOT_EXPORT",
                },
            )
            exported = settings_q.export_non_secret_settings(conn)
            assert exported.settings["grid_density"] == "compact"
            assert "custom_api_key_leak" not in exported.settings
            assert "gemini_api_key" in exported.excluded_secrets
            assert "custom_api_key_leak" in exported.excluded_secrets
            assert "DO_NOT_EXPORT" not in exported.model_dump_json()

            imp_cnt, new_ver, updated = settings_q.import_non_secret_settings(
                conn,
                {
                    "grid_density": "spacious",
                    "gemini_api_key": "SHOULD_BE_IGNORED",
                    "auth_token": "IGNORED_TOO",
                },
            )
            assert imp_cnt == 1
            assert new_ver >= 2
            assert updated["grid_density"] == "spacious"
            assert "gemini_api_key" not in updated
            assert "auth_token" not in updated

        # Write an orphan proxy file on disk
        orphan = cfg.proxies_dir / "micro_320" / "00" / "orphan_999.webp"
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b"RIFF....WEBP")

        health = verify_catalog_health(db, cfg)
        assert health.integrity_status == "ok"
        assert health.schema_version >= 5
        assert health.orphan_proxy_count == 1
        assert health.missing_variant_count == 1
        assert health.ok is False

        # Idle maintenance (PRAGMA optimize + wal_checkpoint(TRUNCATE))
        maint = run_idle_maintenance(db)
        assert maint["optimized"] is True

        # Online VACUUM INTO + zstd backup + restore + integrity_check == 'ok'
        base_dt = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
        backup = create_online_backup(db, cfg, keep_daily=2, keep_weekly=1, now_utc=base_dt)
        assert Path(backup.backup_path).is_file()
        assert backup.compressed_bytes > 0 and backup.uncompressed_bytes > 0

        restored_path = tmp_path / "restored" / "catalog.db"
        restore_backup_to_path(Path(backup.backup_path), restored_path)
        rconn = sqlite3.connect(str(restored_path))
        try:
            assert rconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert rconn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1
        finally:
            rconn.close()

        # Backup rotation: seed 12 synthetic older daily backups -> keep_daily=2, keep_weekly=1 prunes extras
        for days_ago in range(1, 13):
            dt = base_dt - timedelta(days=days_ago)
            dummy = cfg.backups_dir / f"mirrormere_catalog_{dt.strftime('%Y%m%d_%H%M%S')}.db.zst"
            dummy.write_bytes(b"\x28\xb5\x2f\xfdtest")
        pruned, remaining = prune_backups(
            cfg.backups_dir, keep_daily=2, keep_weekly=1, protect_paths={Path(backup.backup_path)}
        )
        assert pruned >= 9
        assert remaining <= 3

        # System health with synthetic Linux battery power_supply dir
        ps_dir = tmp_path / "power_supply"
        (ps_dir / "AC0").mkdir(parents=True)
        (ps_dir / "AC0" / "type").write_text("Mains\n", encoding="utf-8")
        (ps_dir / "AC0" / "online").write_text("0\n", encoding="utf-8")
        (ps_dir / "BAT0").mkdir(parents=True)
        (ps_dir / "BAT0" / "type").write_text("Battery\n", encoding="utf-8")
        (ps_dir / "BAT0" / "capacity").write_text("64\n", encoding="utf-8")

        sys_health = get_system_health(cfg, power_supply_root=ps_dir)
        assert sys_health.on_ac_power is False
        assert sys_health.battery_pct == 64
        assert any("battery" in w.lower() for w in sys_health.warnings)
    finally:
        db.close()
