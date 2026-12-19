"""Comprehensive Milestone 5 tests for Photo Books API, Ops Backup/Verify, Dead-Letter, Settings Transfer & CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q


def _make_m5_app(tmp_path: Path) -> tuple[Any, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
    )
    return app, cfg, db


def _seed_book_assets(db: Database, photos_dir: Path) -> tuple[int, int, int]:
    """Seed one low-res (800x600) and one high-res (4000x3000) photo."""
    photos_dir.mkdir(parents=True, exist_ok=True)
    low_path = photos_dir / "lowres.jpg"
    high_path = photos_dir / "highres.jpg"
    Image.new("RGB", (800, 600), color=(200, 90, 60)).save(low_path, format="JPEG", quality=85)
    Image.new("RGB", (4000, 3000), color=(40, 120, 200)).save(high_path, format="JPEG", quality=80)

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("BookLib", str(photos_dir.resolve())),
            ).fetchone()["id"]
        )
        low_id = int(
            conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day
                )
                VALUES (?, 'lowres.jpg', '', 'lowres.jpg', 'lowres', 'jpg',
                        'photo', 'image/jpeg', ?, 1700000000000000000,
                        800, 600, 1.3333, '2025-07-01T10:00:00Z', 2025, 7, 1)
                RETURNING id
                """,
                (lib_id, low_path.stat().st_size),
            ).fetchone()["id"]
        )
        high_id = int(
            conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day
                )
                VALUES (?, 'highres.jpg', '', 'highres.jpg', 'highres', 'jpg',
                        'photo', 'image/jpeg', ?, 1700000000000000000,
                        4000, 3000, 1.3333, '2025-07-02T10:00:00Z', 2025, 7, 2)
                RETURNING id
                """,
                (lib_id, high_path.stat().st_size),
            ).fetchone()["id"]
        )
        assets_q.sync_asset_search_doc(conn, low_id)
        assets_q.sync_asset_search_doc(conn, high_id)
    return lib_id, low_id, high_id


def test_photo_books_lifecycle_dpi_warning_export_and_csrf(tmp_path: Path) -> None:
    app, _, db = _make_m5_app(tmp_path)
    _, low_id, high_id = _seed_book_assets(db, tmp_path / "photos_book")

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. CSRF enforcement
            assert client.post("/api/books", json={"title": "Blocked"}).status_code == 403
            assert client.post("/api/ops/backup").status_code == 403
            assert client.post("/api/ops/verify").status_code == 403
            assert client.post("/api/settings/import", json={"settings": {}}).status_code == 403

            # 2. Create book
            created = client.post(
                "/api/books",
                json={
                    "title": "Summer Alps 2025",
                    "subtitle": "Family Trip",
                    "page_width_mm": 280.0,
                    "page_height_mm": 216.0,
                    "bleed_mm": 3.0,
                    "min_print_dpi": 240,
                },
                headers=headers,
            )
            assert created.status_code == 201
            book = created.json()
            book_id = book["id"]
            assert book["title"] == "Summer Alps 2025"

            # List & Update book
            assert len(client.get("/api/books").json()["items"]) == 1
            upd = client.patch(
                f"/api/books/{book_id}",
                json={"narrative_arc_summary": "Three days across Bavaria"},
                headers=headers,
            )
            assert upd.status_code == 200
            assert upd.json()["narrative_arc_summary"] == "Three days across Bavaria"

            # 3. Add two spreads & reorder
            s1_resp = client.post(
                f"/api/books/{book_id}/spreads",
                json={"template": "1up_full_bleed", "chapter_title": "Day 1"},
                headers=headers,
            )
            assert s1_resp.status_code == 200
            s2_detail = client.post(
                f"/api/books/{book_id}/spreads",
                json={"template": "1up_full_bleed", "chapter_title": "Day 2"},
                headers=headers,
            ).json()
            spread_ids = [sp["id"] for sp in s2_detail["spreads"]]
            assert len(spread_ids) >= 2
            sp_low = spread_ids[-2]
            sp_high = spread_ids[-1]

            # Update spread caption
            sp_upd = client.patch(
                f"/api/books/{book_id}/spreads/{sp_low}",
                json={"caption": "Early morning mist"},
                headers=headers,
            )
            assert sp_upd.status_code == 200

            # Reorder spreads
            reversed_ids = list(reversed(spread_ids))
            reord = client.post(
                f"/api/books/{book_id}/spreads/reorder",
                json={"spread_ids": reversed_ids},
                headers=headers,
            )
            assert reord.status_code == 200
            assert [sp["id"] for sp in reord.json()["spreads"]] == reversed_ids

            # 4. Assign low-res (800x600) & high-res (4000x3000) slots -> assert <240 DPI warning!
            after_low = client.put(
                f"/api/books/{book_id}/spreads/{sp_low}/slots",
                json={"slot_index": 0, "asset_id": low_id, "caption": "Low res shot"},
                headers=headers,
            ).json()
            low_spread = next(sp for sp in after_low["spreads"] if sp["id"] == sp_low)
            assert low_spread["has_dpi_warning"] is True
            assert low_spread["slots"][0]["dpi_warning"] is True
            assert low_spread["slots"][0]["effective_dpi"] < 240.0

            after_high = client.put(
                f"/api/books/{book_id}/spreads/{sp_high}/slots",
                json={"slot_index": 0, "asset_id": high_id, "caption": "Crisp shot"},
                headers=headers,
            ).json()
            high_spread = next(sp for sp in after_high["spreads"] if sp["id"] == sp_high)
            assert high_spread["has_dpi_warning"] is False
            assert high_spread["slots"][0]["dpi_warning"] is False
            assert high_spread["slots"][0]["effective_dpi"] >= 240.0

            # 5. Export print-ready PDF & download via GET /api/books/{id}/exports/{filename}
            exp = client.post(
                f"/api/books/{book_id}/export",
                json={"format": "pdf"},
                headers=headers,
            )
            assert exp.status_code == 200
            exp_data = exp.json()
            assert exp_data["format"] == "pdf"
            assert exp_data["page_count"] == len(reversed_ids)
            assert exp_data["dpi_warning_count"] == 1
            dl_name = exp_data["download_filename"]
            assert dl_name.endswith(".pdf")

            dl = client.get(f"/api/books/{book_id}/exports/{dl_name}")
            assert dl.status_code == 200
            assert dl.headers["content-type"].startswith("application/pdf")
            assert dl.content.startswith(b"%PDF-")

            # Traversal rejected with 403
            assert client.get(f"/api/books/{book_id}/exports/..secret.pdf").status_code == 403

            # 6. Delete spread & delete book
            del_sp = client.delete(f"/api/books/{book_id}/spreads/{sp_low}", headers=headers)
            assert del_sp.status_code == 200
            assert len(del_sp.json()["spreads"]) == len(reversed_ids) - 1

            del_book = client.delete(f"/api/books/{book_id}", headers=headers)
            assert del_book.status_code == 200
            assert del_book.json() == {"deleted": True}
            assert client.get(f"/api/books/{book_id}").status_code == 404
    finally:
        db.close()


def test_ops_backup_verify_dead_letter_settings_transfer_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(tmp_path / "config"))

    app, _, db = _make_m5_app(tmp_path)
    _, _, high_id = _seed_book_assets(db, tmp_path / "photos_ops")

    # Seed one dead-letter job directly
    with db.write_tx() as conn:
        dl_job_id = int(
            conn.execute(
                """
                INSERT INTO jobs (
                    lane, job_type, priority, asset_id, dedupe_key,
                    payload_json, status, attempts, max_attempts, error_code, last_error
                )
                VALUES (
                    'thumbs', 'thumb_gen', 50, ?, 'thumb_gen:dead_test',
                    '{}', 'dead_letter', 5, 5, 'DECODE_ERROR', 'Corrupted JPEG frame'
                )
                RETURNING id
                """,
                (high_id,),
            ).fetchone()["id"]
        )

    book_id_for_cli: int
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Pipeline status includes system_health
            pstat = client.get("/api/pipeline/status")
            assert pstat.status_code == 200
            sh = pstat.json()["system_health"]
            assert sh is not None
            assert isinstance(sh["on_ac_power"], bool)
            assert sh["disk_free_gib"] > 0

            # 2. Dead-letter list, CSRF guard, retry & cancel
            dl_list = client.get("/api/pipeline/dead-letter?limit=20").json()["items"]
            assert len(dl_list) == 1
            assert dl_list[0]["id"] == dl_job_id
            assert dl_list[0]["error_code"] == "DECODE_ERROR"

            assert client.post(f"/api/pipeline/jobs/{dl_job_id}/retry").status_code == 403
            retried = client.post(f"/api/pipeline/jobs/{dl_job_id}/retry", headers=headers)
            assert retried.status_code == 200 and retried.json() == {"ok": True}
            assert client.get("/api/pipeline/dead-letter").json()["items"] == []

            cancelled = client.post(f"/api/pipeline/jobs/{dl_job_id}/cancel", headers=headers)
            assert cancelled.status_code == 200 and cancelled.json() == {"ok": True}

            # 3. Online backup & catalog verify
            bkp = client.post("/api/ops/backup", headers=headers)
            assert bkp.status_code == 200
            bdata = bkp.json()
            assert bdata["filename"].endswith(".db.zst")
            assert Path(bdata["backup_path"]).is_file()
            assert bdata["compressed_bytes"] > 0

            ver = client.post("/api/ops/verify", headers=headers)
            assert ver.status_code == 200
            assert ver.json()["ok"] is True
            assert ver.json()["integrity_status"] == "ok"
            assert ver.json()["schema_version"] >= 5

            # 4. Non-secret settings export/import (never leaks stored Gemini key!)
            secret_val = "AIzaNeverExportedSecretKey9999"
            client.put(
                "/api/settings/secrets/gemini-api-key",
                json={"api_key": secret_val},
                headers=headers,
            )
            exp_s = client.get("/api/settings/export")
            assert exp_s.status_code == 200
            assert secret_val not in exp_s.text
            assert "gemini_api_key" in exp_s.json()["excluded_secrets"]

            imp_s = client.post(
                "/api/settings/import",
                json={
                    "settings": {
                        "proxy_cache_max_gib": "45",
                        "gemini_api_key": "injected-secret-should-be-ignored",
                    }
                },
                headers=headers,
            )
            assert imp_s.status_code == 200
            assert imp_s.json()["imported_count"] == 1
            after_s = client.get("/api/settings").json()["settings"]
            assert after_s["proxy_cache_max_gib"] == "45"
            assert "gemini_api_key" not in after_s

            # Create a book for CLI export-book test
            book_res = client.post(
                "/api/books",
                json={"title": "CLI Export Book"},
                headers=headers,
            ).json()
            book_id_for_cli = book_res["id"]
            sp_id = client.post(
                f"/api/books/{book_id_for_cli}/spreads",
                json={"template": "1up_full_bleed"},
                headers=headers,
            ).json()["spreads"][-1]["id"]
            client.put(
                f"/api/books/{book_id_for_cli}/spreads/{sp_id}/slots",
                json={"slot_index": 0, "asset_id": high_id},
                headers=headers,
            )
    finally:
        db.close()

    # 5. CLI: mirrormere backup --json, verify --json, export-book --json
    runner = CliRunner()
    cli_bkp = runner.invoke(cli_app, ["backup", "--json"])
    assert cli_bkp.exit_code == 0, cli_bkp.output
    assert Path(json.loads(cli_bkp.output)["backup_path"]).is_file()

    cli_ver = runner.invoke(cli_app, ["verify", "--json"])
    assert cli_ver.exit_code == 0, cli_ver.output
    assert json.loads(cli_ver.output)["ok"] is True

    cli_pdf = tmp_path / "cli_book.pdf"
    cli_exp = runner.invoke(
        cli_app,
        ["export-book", str(book_id_for_cli), "--format", "pdf", "--output", str(cli_pdf), "--json"],
    )
    assert cli_exp.exit_code == 0, cli_exp.output
    exp_out = json.loads(cli_exp.output)
    assert exp_out["format"] == "pdf"
    assert cli_pdf.is_file() and cli_pdf.read_bytes().startswith(b"%PDF-")
