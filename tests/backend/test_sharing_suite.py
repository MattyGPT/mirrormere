"""Comprehensive test suite for the Multi-Channel Sharing Suite & Shared Links backend."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.routes import sharing as sharing_routes
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.models import ParametricRecipe
from mirrormere.worker.handlers import gallery_exporter
from mirrormere.worker.handlers.scanner import (
    is_ignored_dir_name,
    is_sync_temp_filename,
    scan_directory_tree,
)
from mirrormere.worker.handlers.share_renderer import render_share_image


def _make_test_env(
    tmp_path: Path,
) -> tuple[FastAPI, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    app = FastAPI()
    app.state.config = cfg
    app.state.db = db
    app.state.use_keyring = False
    app.include_router(sharing_routes.router)
    app.include_router(sharing_routes.public_router)
    return app, cfg, db


def _write_jpeg_with_gps_exif(
    path: Path,
    *,
    size: tuple[int, int] = (2400, 1600),
    color: tuple[int, int, int] = (70, 100, 140),
    make: str = "SecretCameraMake",
    model: str = "SecretModelX9",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[271] = make  # Make
    exif[272] = model  # Model
    exif[305] = "OriginalCameraFirmware 1.2"  # Software
    exif[34853] = {
        1: "N",
        2: (37.0, 46.0, 30.0),
        3: "W",
        4: (122.0, 25.0, 10.0),
    }
    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _insert_library(db: Database, root_path: Path, name: str = "Main") -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
            (name, str(root_path)),
        ).fetchone()
    assert row is not None
    return int(row["id"])


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    width: int = 2400,
    height: int = 1600,
    captured_at_utc: str = "2026-08-10T14:30:00.000Z",
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")
    aspect = round(width / height, 4) if height > 0 else 1.0
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                user_caption, status
            )
            VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 65536, 1,
                    ?, ?, ?, ?, 2026, 8, 10, ?, 'active')
            RETURNING id
            """,
            (
                library_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext,
                width,
                height,
                aspect,
                captured_at_utc,
                user_caption,
            ),
        ).fetchone()
    assert row is not None
    return int(row["id"])


def test_migration_0013_creates_sharing_tables_and_indexes(tmp_path: Path) -> None:
    _app, _cfg, db = _make_test_env(tmp_path)
    try:
        with db.read_conn() as conn:
            tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            indexes = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            mig = conn.execute(
                "SELECT version, name FROM schema_migrations WHERE version = 13"
            ).fetchone()

        assert {"shared_links", "shared_link_assets", "share_destinations"}.issubset(tables)
        assert {
            "idx_shared_links_token",
            "idx_shared_links_status_created",
            "idx_shared_link_assets_link_pos",
        }.issubset(indexes)
        assert mig is not None
        assert str(mig["name"]) == "sharing_hub"
    finally:
        db.close()


def test_render_share_image_strips_gps_exif_scales_and_bakes_edits(tmp_path: Path) -> None:
    _app, cfg, db = _make_test_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, lib_root)
        orig_path = _write_jpeg_with_gps_exif(
            lib_root / "trip" / "coast.jpg",
            size=(2400, 1600),
            color=(60, 80, 100),
        )
        orig_sha_before = hashlib.sha256(orig_path.read_bytes()).hexdigest()
        asset_id = _insert_asset(db, lib_id, rel_path="trip/coast.jpg", width=2400, height=1600)

        # Confirm source really carries GPS + camera EXIF before rendering
        with Image.open(orig_path) as src_im:
            src_exif = src_im.getexif()
            assert src_exif.get(271) == "SecretCameraMake"
            assert 34853 in src_exif

        # 1. Strip metadata + compact preset (1280 long edge)
        stripped_bytes, mime, fname = render_share_image(
            db,
            asset_id,
            strip_metadata=True,
            bake_edits=False,
            size_preset="compact",
            output_format="jpeg",
            config=cfg,
        )
        assert mime == "image/jpeg"
        assert fname == "coast.jpg"
        assert b"SecretCameraMake" not in stripped_bytes
        assert b"SecretModelX9" not in stripped_bytes
        assert b"Exif\x00\x00" not in stripped_bytes
        with Image.open(io.BytesIO(stripped_bytes)) as out_im:
            assert max(out_im.size) == 1280
            assert len(out_im.getexif()) == 0

        # 2. Preserve EXIF when strip_metadata=False + original size
        kept_bytes, _mime2, _fname2 = render_share_image(
            db,
            asset_id,
            strip_metadata=False,
            bake_edits=False,
            size_preset="original",
            output_format="jpeg",
            config=cfg,
        )
        with Image.open(io.BytesIO(kept_bytes)) as kept_im:
            assert kept_im.size == (2400, 1600)
            kept_exif = kept_im.getexif()
            assert kept_exif.get(271) == "SecretCameraMake"

        # 3. Bake active parametric edit stack (positive exposure noticeably brightens pixels)
        with db.write_tx() as wconn:
            edits_q.save_edit_stack(
                wconn,
                asset_id,
                ParametricRecipe(exposure_ev=2.0),
                source="user",
                note="Brighten for sharing",
            )
        edited_bytes, _, _ = render_share_image(
            db,
            asset_id,
            strip_metadata=True,
            bake_edits=True,
            size_preset="compact",
            output_format="png",
            config=cfg,
        )
        raw_bytes, _, _ = render_share_image(
            db,
            asset_id,
            strip_metadata=True,
            bake_edits=False,
            size_preset="compact",
            output_format="png",
            config=cfg,
        )
        edited_mean = float(np.asarray(Image.open(io.BytesIO(edited_bytes))).mean())
        raw_mean = float(np.asarray(Image.open(io.BytesIO(raw_bytes))).mean())
        assert edited_mean > raw_mean + 35.0

        # 4. Bake active accepted AI variant takes precedence over original pixels
        variant_rel = f"{asset_id}/ai_clean.png"
        variant_path = cfg.variants_dir / variant_rel
        variant_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (600, 400), (220, 40, 40)).save(variant_path, format="PNG")
        v_bytes = variant_path.read_bytes()
        with db.write_tx() as wconn:
            edits_q.create_asset_variant(
                wconn,
                asset_id=asset_id,
                variant_type="rendered_export",
                rel_path=variant_rel,
                width=600,
                height=400,
                byte_size=len(v_bytes),
                sha256=hashlib.sha256(v_bytes).hexdigest(),
                fmt="png",
                is_ai_generated=False,
                status="accepted",
                is_active=True,
            )
        var_rendered, _, _ = render_share_image(
            db,
            asset_id,
            strip_metadata=True,
            bake_edits=True,
            size_preset="2k",
            output_format="png",
            config=cfg,
        )
        arr = np.asarray(Image.open(io.BytesIO(var_rendered)))
        assert arr[:, :, 0].mean() > 200.0
        assert arr[:, :, 2].mean() < 60.0

        # Original library photo is strictly untouched (read-only guarantee)
        assert hashlib.sha256(orig_path.read_bytes()).hexdigest() == orig_sha_before
    finally:
        db.close()


def test_clipboard_zip_folder_google_photos_and_reveal_endpoints(tmp_path: Path) -> None:
    app, cfg, db = _make_test_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, lib_root)
        _write_jpeg_with_gps_exif(lib_root / "sunset.jpg", size=(1600, 1200), color=(210, 120, 70))
        _write_jpeg_with_gps_exif(lib_root / "forest.jpg", size=(1600, 1200), color=(40, 130, 65))
        a1 = _insert_asset(db, lib_id, rel_path="sunset.jpg", width=1600, height=1200)
        a2 = _insert_asset(db, lib_id, rel_path="forest.jpg", width=1600, height=1200)

        # Mock wl-copy clipboard runner
        captured_clipboard: list[tuple[list[str], bytes]] = []
        app.state.clipboard_which = lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None

        def _mock_clip_run(cmd: list[str], data: bytes) -> bool:
            captured_clipboard.append((cmd, data))
            return True

        app.state.clipboard_runner = _mock_clip_run

        with TestClient(app) as client:
            # 1. Clipboard copy via wl-copy
            resp = client.post(
                "/api/share/clipboard",
                json={
                    "asset_id": a1,
                    "strip_metadata": True,
                    "bake_edits": True,
                    "size_preset": "compact",
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["copied"] is True
            assert body["method"] == "wl-copy"
            assert body["filename"] == "sunset.png"
            assert body["byte_size"] > 0
            assert len(captured_clipboard) == 1
            assert captured_clipboard[0][0] == ["/usr/bin/wl-copy", "--type", "image/png"]
            assert captured_clipboard[0][1].startswith(b"\x89PNG\r\n\x1a\n")

            # 2. Clipboard fallback to xclip when wl-copy is absent, and graceful "none" when neither exists
            app.state.clipboard_which = lambda name: "/usr/bin/xclip" if name == "xclip" else None
            resp_xclip = client.post("/api/share/clipboard", json={"asset_id": a1})
            assert resp_xclip.status_code == 200
            assert resp_xclip.json()["copied"] is True
            assert resp_xclip.json()["method"] == "xclip"

            app.state.clipboard_which = lambda _name: None
            resp_none = client.post("/api/share/clipboard", json={"asset_id": a1})
            assert resp_none.status_code == 200
            assert resp_none.json()["copied"] is False
            assert resp_none.json()["method"] == "none"

            # 2b. Clean folder export to explicit output_dir
            folder_out = cfg.data_dir / "exports" / "custom_out"
            folder_resp = client.post(
                "/api/share/export",
                json={
                    "asset_ids": [a1],
                    "mode": "folder",
                    "output_dir": str(folder_out),
                    "strip_metadata": True,
                    "size_preset": "compact",
                    "output_format": "webp",
                },
            )
            assert folder_resp.status_code == 200
            folder_data = folder_resp.json()
            assert folder_data["exported_count"] == 1
            assert folder_data["handoff_url"] is None
            assert Path(folder_data["files"][0]).suffix == ".webp"

            # 3. ZIP download export
            zip_resp = client.post(
                "/api/share/export",
                json={
                    "asset_ids": [a1, a2],
                    "mode": "zip_download",
                    "album_name": "Summer Trip",
                    "strip_metadata": True,
                    "size_preset": "compact",
                    "output_format": "jpeg",
                },
            )
            assert zip_resp.status_code == 200
            assert zip_resp.headers["content-type"] == "application/zip"
            assert "Summer Trip.zip" in zip_resp.headers["content-disposition"]
            with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
                names = set(zf.namelist())
                assert names == {"sunset.jpg", "forest.jpg"}
                for name in names:
                    raw = zf.read(name)
                    assert b"SecretCameraMake" not in raw
                    assert len(Image.open(io.BytesIO(raw)).getexif()) == 0

            # 4. Google Photos staging handoff
            gp_resp = client.post(
                "/api/share/export",
                json={
                    "asset_ids": [a1, a2],
                    "mode": "google_photos_handoff",
                    "album_name": "Family Highlights",
                    "strip_metadata": True,
                    "size_preset": "2k",
                },
            )
            assert gp_resp.status_code == 200
            gp_data = gp_resp.json()
            assert gp_data["exported_count"] == 2
            assert gp_data["handoff_url"] == "https://photos.google.com"
            assert gp_data["total_bytes"] > 0
            staged_dir = Path(gp_data["output_dir"])
            assert staged_dir.is_dir()
            assert staged_dir.is_relative_to(cfg.data_dir / "exports" / "google_photos")
            for fpath in gp_data["files"]:
                raw = Path(fpath).read_bytes()
                assert b"SecretCameraMake" not in raw

            # 5. Reveal path safely opens allowed dir and rejects outside paths
            revealed_paths: list[Path] = []
            app.state.reveal_opener = lambda p: (revealed_paths.append(p) or True)

            rev_ok = client.post("/api/share/reveal", json={"path": str(staged_dir)})
            assert rev_ok.status_code == 200
            assert rev_ok.json()["opened"] is True
            assert revealed_paths == [staged_dir.resolve()]

            rev_forbidden = client.post("/api/share/reveal", json={"path": "/etc"})
            assert rev_forbidden.status_code == 403

            rev_missing = client.post(
                "/api/share/reveal",
                json={"path": str(cfg.data_dir / "does_not_exist")},
            )
            assert rev_missing.status_code == 404
    finally:
        db.close()


def test_live_share_links_album_password_isolation_revocation_and_expiry(tmp_path: Path) -> None:
    app, _cfg, db = _make_test_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, lib_root)
        _write_jpeg_with_gps_exif(lib_root / "shared_1.jpg", size=(1600, 1200), color=(90, 140, 200))
        _write_jpeg_with_gps_exif(lib_root / "private_unshared.jpg", size=(800, 600), color=(10, 10, 10))
        shared_id = _insert_asset(
            db, lib_id, rel_path="shared_1.jpg", user_caption="Golden hour at the beach"
        )
        unshared_id = _insert_asset(db, lib_id, rel_path="private_unshared.jpg")

        with TestClient(app) as client:
            # 1. Create open link
            create_resp = client.post(
                "/api/share/links",
                json={
                    "title": "Weekend Escape",
                    "asset_ids": [shared_id],
                    "strip_metadata": True,
                    "bake_edits": True,
                    "size_preset": "compact",
                    "allow_download": True,
                },
            )
            assert create_resp.status_code == 200
            link = create_resp.json()
            token = link["token"]
            assert link["status"] == "active"
            assert link["asset_count"] == 1
            assert link["cover_asset_id"] == shared_id
            assert link["has_password"] is False
            assert link["share_url"].endswith(f"/s/{token}")

            # 2. Public HTML album renders and increments view_count
            page = client.get(f"/s/{token}")
            assert page.status_code == 200
            assert "Weekend Escape" in page.text
            assert f"/s/{token}/media/{shared_id}" in page.text
            assert "Download" in page.text

            links_list = client.get("/api/share/links").json()["links"]
            assert len(links_list) == 1
            assert links_list[0]["view_count"] == 1

            # 3. Shared media serves stripped JPEG; unshared asset strictly 404!
            media_ok = client.get(f"/s/{token}/media/{shared_id}")
            assert media_ok.status_code == 200
            assert media_ok.headers["content-type"] == "image/jpeg"
            assert b"SecretCameraMake" not in media_ok.content

            media_leak = client.get(f"/s/{token}/media/{unshared_id}")
            assert media_leak.status_code == 404

            # 4. Revoke link -> immediately invalidates public page & media (410 Gone)
            del_resp = client.delete(f"/api/share/links/{link['id']}")
            assert del_resp.status_code == 200
            assert del_resp.json()["status"] == "revoked"
            assert del_resp.json()["revoked_at"] is not None

            assert client.get(f"/s/{token}").status_code == 410
            assert client.get(f"/s/{token}/media/{shared_id}").status_code == 410

            # 5. Password-protected link (verify PBKDF2 hash stored, never plaintext)
            pw_resp = client.post(
                "/api/share/links",
                json={
                    "title": "Secret Family Album",
                    "asset_ids": [shared_id],
                    "password": "correct-horse-battery",
                    "allow_download": False,
                },
            )
            assert pw_resp.status_code == 200
            pw_link = pw_resp.json()
            pw_token = pw_link["token"]
            assert pw_link["has_password"] is True

            with db.read_conn() as rconn:
                stored_hash = str(
                    rconn.execute(
                        "SELECT password_hash FROM shared_links WHERE id = ?",
                        (pw_link["id"],),
                    ).fetchone()["password_hash"]
                )
            assert stored_hash.startswith("pbkdf2_sha256$")
            assert "correct-horse-battery" not in stored_hash

            # Locked state: HTML shows password prompt, media returns 401
            locked_page = client.get(f"/s/{pw_token}")
            assert locked_page.status_code == 200
            assert "password-protected" in locked_page.text
            assert f"/s/{pw_token}/media/{shared_id}" not in locked_page.text
            assert client.get(f"/s/{pw_token}/media/{shared_id}").status_code == 401

            # Wrong password -> 401
            bad_unlock = client.post(
                f"/s/{pw_token}/unlock",
                json={"password": "wrong-password"},
            )
            assert bad_unlock.status_code == 401

            # Right password -> sets HttpOnly cookie and grants access
            good_unlock = client.post(
                f"/s/{pw_token}/unlock",
                json={"password": "correct-horse-battery"},
            )
            assert good_unlock.status_code == 200
            assert good_unlock.json()["unlocked"] is True
            cookie_name = f"mm_share_{pw_token[:12]}"
            assert cookie_name in good_unlock.cookies
            assert "httponly" in good_unlock.headers.get("set-cookie", "").lower()

            unlocked_page = client.get(f"/s/{pw_token}")
            assert unlocked_page.status_code == 200
            assert f"/s/{pw_token}/media/{shared_id}" in unlocked_page.text
            assert 'download="shared_1.jpg"' not in unlocked_page.text

            assert client.get(f"/s/{pw_token}/media/{shared_id}").status_code == 200
            # Downloads disabled -> 403 on ?download=1
            assert client.get(f"/s/{pw_token}/media/{shared_id}?download=1").status_code == 403
            # Still never leaks unshared assets even when unlocked!
            assert client.get(f"/s/{pw_token}/media/{unshared_id}").status_code == 404

            # Verify HTML form unlock works, while insecure ?p= query param is strictly ignored
            with TestClient(app) as fresh_client:
                form_unlock = fresh_client.post(
                    f"/s/{pw_token}/unlock",
                    data={"password": "correct-horse-battery"},
                    follow_redirects=False,
                )
                assert form_unlock.status_code == 303
                assert cookie_name in form_unlock.cookies
                assert fresh_client.get(f"/s/{pw_token}/media/{shared_id}").status_code == 200

            with TestClient(app) as query_client:
                q_page = query_client.get(f"/s/{pw_token}?p=correct-horse-battery")
                assert q_page.status_code == 200
                assert "password-protected" in q_page.text
                assert f"/s/{pw_token}/media/{shared_id}" not in q_page.text
                assert cookie_name not in q_page.cookies
                assert query_client.get(f"/s/{pw_token}/media/{shared_id}?p=correct-horse-battery").status_code == 401

            # 6. Expiry check
            exp_resp = client.post(
                "/api/share/links",
                json={
                    "title": "Ephemeral Preview",
                    "asset_ids": [shared_id],
                    "expires_in_hours": 24,
                },
            )
            exp_link = exp_resp.json()
            past_iso = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            with db.write_tx() as wconn:
                wconn.execute(
                    "UPDATE shared_links SET expires_at = ? WHERE id = ?",
                    (past_iso, exp_link["id"]),
                )

            assert client.get(f"/s/{exp_link['token']}").status_code == 410
            assert client.get(f"/s/{exp_link['token']}/media/{shared_id}").status_code == 410
            refreshed = [
                item
                for item in client.get("/api/share/links").json()["links"]
                if item["id"] == exp_link["id"]
            ][0]
            assert refreshed["status"] == "expired"
    finally:
        db.close()


def test_pluggable_destinations_and_publishers_encrypted_static_and_s3_r2(tmp_path: Path) -> None:
    app, cfg, db = _make_test_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, lib_root)
        _write_jpeg_with_gps_exif(lib_root / "mountain.jpg", size=(1600, 1200), color=(80, 110, 150))
        a1 = _insert_asset(db, lib_id, rel_path="mountain.jpg", user_caption="Alpine Ridge")

        s3_uploads: list[dict[str, Any]] = []

        def _mock_s3_handler(request: httpx.Request) -> httpx.Response:
            s3_uploads.append(
                {
                    "method": request.method,
                    "url": str(request.url),
                    "headers": dict(request.headers),
                    "size": len(request.content),
                    "content": request.content,
                }
            )
            return httpx.Response(200, text="")

        app.state.share_http_transport = httpx.MockTransport(_mock_s3_handler)

        with TestClient(app) as client:
            # 1. Create S3/R2 destination & verify secret masking in API + SQLite
            dest_resp = client.post(
                "/api/share/destinations",
                json={
                    "name": "Personal R2 Bucket",
                    "provider": "s3_r2",
                    "config": {
                        "endpoint_url": "https://r2.example.invalid",
                        "bucket": "family-albums",
                        "public_base_url": "https://photos.example.invalid",
                        "region": "auto",
                        "access_key_id": "AKIAEXAMPLE12345",
                        "secret_access_key": "super-secret-r2-key-9876",
                    },
                    "is_default": True,
                },
            )
            assert dest_resp.status_code == 200
            dest = dest_resp.json()
            assert "super-secret-r2-key-9876" not in json.dumps(dest)
            assert dest["config"]["secret_access_key_configured"] is True
            assert dest["config"]["secret_access_key_hint"] == "...9876"

            with db.read_conn() as rconn:
                raw_cfg = str(
                    rconn.execute(
                        "SELECT config_json FROM share_destinations WHERE id = ?",
                        (dest["id"],),
                    ).fetchone()["config_json"]
                )
            assert "super-secret-r2-key-9876" not in raw_cfg

            # List destinations
            listed = client.get("/api/share/destinations").json()["destinations"]
            assert len(listed) == 1
            assert listed[0]["id"] == dest["id"]

            # 2. Publish via encrypted_gallery (delegates to gallery_exporter.py)
            enc_dir = tmp_path / "out_encrypted"
            enc_resp = client.post(
                "/api/share/publish",
                json={
                    "provider": "encrypted_gallery",
                    "title": "Private Vault",
                    "asset_ids": [a1],
                    "output_dir": str(enc_dir),
                    "password": "vault-password-42",
                    "strip_metadata": True,
                    "size_preset": "compact",
                },
            )
            assert enc_resp.status_code == 200
            enc_data = enc_resp.json()
            assert enc_data["provider"] == "encrypted_gallery"
            assert enc_data["published_count"] == 1
            enc_html = (enc_dir / "index.html").read_text(encoding="utf-8")
            assert "AES-256-GCM" in enc_html
            m = re.search(r"const ENCRYPTED_GALLERY = (\{.*?\});", enc_html)
            assert m is not None
            decrypted = gallery_exporter.decrypt_gallery_envelope(
                json.loads(m.group(1)),
                "vault-password-42",
            )
            assert decrypted["title"] == "Private Vault"
            assert len(decrypted["items"]) == 1

            # 3. Publish via self_hosted_static
            static_dir = tmp_path / "out_static"
            static_resp = client.post(
                "/api/share/publish",
                json={
                    "provider": "self_hosted_static",
                    "title": "Mountain Weekend",
                    "asset_ids": [a1],
                    "output_dir": str(static_dir),
                    "strip_metadata": True,
                    "size_preset": "compact",
                },
            )
            assert static_resp.status_code == 200
            static_data = static_resp.json()
            assert static_data["provider"] == "self_hosted_static"
            assert static_data["published_count"] == 1
            assert (static_dir / "index.html").is_file()
            assert (static_dir / "static" / "share-gallery.css").is_file()
            assert (static_dir / "static" / "share-gallery.js").is_file()
            photos_files = list((static_dir / "photos").glob("*.jpg"))
            assert len(photos_files) == 1
            assert b"SecretCameraMake" not in photos_files[0].read_bytes()

            # 4. Publish via s3_r2 (mocked httpx transport with SigV4 verification)
            s3_resp = client.post(
                "/api/share/publish",
                json={
                    "provider": "s3_r2",
                    "title": "Cloud Share",
                    "asset_ids": [a1],
                    "destination_id": dest["id"],
                    "strip_metadata": True,
                    "size_preset": "compact",
                },
            )
            assert s3_resp.status_code == 200
            s3_data = s3_resp.json()
            assert s3_data["provider"] == "s3_r2"
            assert s3_data["published_count"] == 1
            assert s3_data["url"] is not None
            assert s3_data["url"].startswith("https://photos.example.invalid/albums/")
            assert s3_data["url"].endswith("/index.html")
            assert len(s3_uploads) == 4  # 1 photo + static/share-gallery.{css,js} + index.html
            assert any(u["url"].endswith("/static/share-gallery.css") for u in s3_uploads)
            assert any(u["url"].endswith("/static/share-gallery.js") for u in s3_uploads)
            for req_rec in s3_uploads:
                assert req_rec["method"] == "PUT"
                hdrs = {k.lower(): v for k, v in req_rec["headers"].items()}
                assert hdrs["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE12345/")
                assert "x-amz-date" in hdrs
                assert "x-amz-content-sha256" in hdrs
            photo_upload = next(u for u in s3_uploads if u["url"].endswith(".jpg"))
            assert b"SecretCameraMake" not in photo_upload["content"]

            # 5. Delete destination cleans up row and secrets
            del_dest = client.delete(f"/api/share/destinations/{dest['id']}")
            assert del_dest.status_code == 200
            assert del_dest.json()["deleted"] is True
            assert client.get("/api/share/destinations").json()["destinations"] == []
            assert not (cfg.data_dir / "secrets.json").read_text(encoding="utf-8").__contains__(
                "super-secret-r2-key-9876"
            )
    finally:
        db.close()


def test_create_app_wiring_remote_auth_public_share_and_resilio_guard(tmp_path: Path) -> None:
    """Verify create_app() mounts /api/inbox, /api/share, /s/* with remote bearer+CSRF middleware and Resilio guard."""
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    remote_token = "tailscale-companion-secret-token-2026"
    csrf_token = "csrf-integration-token-2026"

    main_root = tmp_path / "main_photos"
    inbox_root = tmp_path / "camera_uploads"
    main_root.mkdir(parents=True, exist_ok=True)
    inbox_root.mkdir(parents=True, exist_ok=True)
    _write_jpeg_with_gps_exif(main_root / "sunset.jpg", size=(1200, 900), color=(210, 120, 60))

    # Resilio Sync settle-guard verification (.!sync, .bts, .sync dir/files ignored)
    assert is_sync_temp_filename("IMG_001.jpg.!sync") is True
    assert is_sync_temp_filename("IMG_002.jpg.bts") is True
    assert is_sync_temp_filename(".sync") is True
    assert is_sync_temp_filename(".sync.tmp") is True
    assert is_sync_temp_filename("IMG_003.jpg") is False
    assert is_ignored_dir_name(".sync") is True

    _write_jpeg_with_gps_exif(inbox_root / "ready.jpg", size=(640, 480))
    (inbox_root / "transferring.jpg.!sync").write_bytes(b"partial-resilio-bytes")
    (inbox_root / "placeholder.jpg.bts").write_bytes(b"resilio-bts-placeholder")
    (inbox_root / ".sync").mkdir(exist_ok=True)
    _write_jpeg_with_gps_exif(inbox_root / ".sync" / "hidden.jpg", size=(640, 480))
    discovered, _ = scan_directory_tree(inbox_root)
    assert [f.filename for f in discovered] == ["ready.jpg"]

    main_lib_id = _insert_library(db, main_root, name="Main Photos")
    asset_id = _insert_asset(db, main_lib_id, rel_path="sunset.jpg")

    app = create_app(
        config=cfg,
        db=db,
        csrf_token=csrf_token,
        allow_test_hosts=True,
        bearer_token=remote_token,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
    )

    auth_headers = {"Authorization": f"Bearer {remote_token}"}
    mutating_headers = {**auth_headers, CSRF_HEADER: csrf_token}

    try:
        with TestClient(app) as client:
            # 1. /api/inbox/* and /api/share/* enforce bearer token when enabled
            assert client.get("/api/inbox/libraries").status_code == 401
            assert client.get("/api/share/links").status_code == 401

            # 2. Mutating /api/inbox/* and /api/share/* enforce CSRF even with valid bearer token
            assert (
                client.post(
                    "/api/inbox/libraries",
                    headers=auth_headers,
                    json={"root_path": str(inbox_root), "name": "Camera Uploads", "role": "inbox"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/share/links",
                    headers=auth_headers,
                    json={"title": "Blocked", "asset_ids": [asset_id]},
                ).status_code
                == 403
            )

            # 3. With bearer + CSRF, /api/inbox/libraries works and LibraryOut exposes role='inbox' vs 'main'
            add_inbox = client.post(
                "/api/inbox/libraries",
                headers=mutating_headers,
                json={
                    "root_path": str(inbox_root),
                    "name": "Camera Uploads",
                    "role": "inbox",
                    "auto_scan": False,
                },
            )
            assert add_inbox.status_code == 200
            assert add_inbox.json()["role"] == "inbox"

            libs_resp = client.get("/api/libraries", headers=auth_headers)
            assert libs_resp.status_code == 200
            roles_by_name = {lib["name"]: lib["role"] for lib in libs_resp.json()}
            assert roles_by_name["Main Photos"] == "main"
            assert roles_by_name["Camera Uploads"] == "inbox"

            # 4. Create password-protected shared link via /api/share/links
            create_link = client.post(
                "/api/share/links",
                headers=mutating_headers,
                json={
                    "title": "Tailscale Family Share",
                    "asset_ids": [asset_id],
                    "password": "sunset-pass",
                    "strip_metadata": True,
                },
            )
            assert create_link.status_code == 200
            token = create_link.json()["token"]

            # 5. Public /s/{token}, POST /s/{token}/unlock, and GET /s/{token}/media/{id}
            #    work WITHOUT bearer token AND WITHOUT CSRF header!
            with TestClient(app) as public_client:
                locked_html = public_client.get(f"/s/{token}")
                assert locked_html.status_code == 200
                assert "password-protected" in locked_html.text

                assert public_client.get(f"/s/{token}/media/{asset_id}").status_code == 401

                unlock_resp = public_client.post(
                    f"/s/{token}/unlock",
                    data={"password": "sunset-pass"},
                    follow_redirects=False,
                )
                assert unlock_resp.status_code == 303

                unlocked_html = public_client.get(f"/s/{token}")
                assert unlocked_html.status_code == 200
                assert "Tailscale Family Share" in unlocked_html.text

                media_resp = public_client.get(f"/s/{token}/media/{asset_id}")
                assert media_resp.status_code == 200
                assert media_resp.headers["content-type"] == "image/jpeg"
                assert b"SecretCameraMake" not in media_resp.content
    finally:
        db.close()


def test_oci_edge_editorial_gallery_slug_og_zip_favorites_video_and_readonly_standby(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """End-to-end test for OCI Edge direct share galleries, vanity slugs, WebP tiers,
    OpenGraph cards, ZIP download, guest favorites, video Range streaming, and
    read-only OCI standby serving with zero originals and instant revocation."""
    import shutil as _shutil

    monkeypatch.setenv("MIRRORMERE_PUBLIC_ORIGIN", "https://mirrormere.app")

    app, cfg, db = _make_test_env(tmp_path / "primary")
    standby_app, standby_cfg, standby_db = _make_test_env(tmp_path / "oci_standby")
    standby_app.state.read_only_mode = True
    pushed_tokens: list[str] = []

    def _mock_oci_push(src_cfg: BootstrapConfig, token: str) -> tuple[bool, str]:
        pushed_tokens.append(token)
        src_shares = src_cfg.shares_dir
        dst_shares = standby_cfg.shares_dir
        dst_shares.mkdir(parents=True, exist_ok=True)
        src_bundle = src_shares / token
        dst_bundle = dst_shares / token
        if dst_bundle.exists():
            _shutil.rmtree(dst_bundle)
        if src_bundle.is_dir():
            _shutil.copytree(src_bundle, dst_bundle)
        slugs_src = src_shares / "_slugs.json"
        if slugs_src.is_file():
            _shutil.copy2(slugs_src, dst_shares / "_slugs.json")
        return True, "Synced to mock OCI edge"

    app.state.oci_edge_publisher = _mock_oci_push

    try:
        lib_root = tmp_path / "primary_photos"
        lib_id = _insert_library(db, lib_root)
        _write_jpeg_with_gps_exif(lib_root / "portrait.jpg", size=(1200, 1800), color=(180, 110, 90))
        _write_jpeg_with_gps_exif(lib_root / "landscape.jpg", size=(2000, 1200), color=(45, 95, 160))
        # Minimal MP4 file for video range streaming verification
        vid_path = lib_root / "clip.mp4"
        vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 512))

        a_portrait = _insert_asset(
            db, lib_id, rel_path="portrait.jpg", width=1200, height=1800, user_caption="Smiling portrait"
        )
        a_land = _insert_asset(
            db, lib_id, rel_path="landscape.jpg", width=2000, height=1200, user_caption="Sunset vista"
        )
        with db.write_tx() as wconn:
            v_row = wconn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio, duration_ms,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    user_caption, status
                )
                VALUES (?, 'clip.mp4', '', 'clip.mp4', 'clip', 'mp4',
                        'video', 'video/mp4', 536, 1, 1280, 720, 1.7778, 12500,
                        '2026-11-14T18:00:00.000Z', 2026, 11, 14, 'Family clip', 'active')
                RETURNING id
                """,
                (lib_id,),
            ).fetchone()
            assert v_row is not None
            a_video = int(v_row["id"])

        with TestClient(app) as client, TestClient(standby_app) as oci_client:
            # 1. Edge status reports public origin
            status_resp = client.get("/api/share/edge-status")
            assert status_resp.status_code == 200
            assert status_resp.json()["public_origin"] == "https://mirrormere.app"

            # 2. Create gallery with custom slug, editorial theme, description, cover, and favorites
            create_resp = client.post(
                "/api/share/links",
                json={
                    "title": "Demich Visit - Nov 14",
                    "slug": "Demich Visit Nov 14!",
                    "description": "Tap the heart on any photos you'd like printed!",
                    "theme": "paper",
                    "cover_asset_id": a_land,
                    "asset_ids": [a_portrait, a_land, a_video],
                    "strip_metadata": True,
                    "bake_edits": True,
                    "size_preset": "2k",
                    "allow_download": True,
                    "allow_favorites": True,
                },
            )
            assert create_resp.status_code == 200
            link = create_resp.json()
            assert link["slug"] == "demich-visit-nov-14"
            assert link["theme"] == "paper"
            assert link["cover_asset_id"] == a_land
            assert link["share_url"] == "https://mirrormere.app/s/demich-visit-nov-14"
            assert link["edge_status"] == "synced"
            assert link["provider"] == "oci_edge"
            assert link["token"] in pushed_tokens
            bver = link["bundle_version"]
            assert bver

            # Duplicate slug rejected cleanly
            dup_resp = client.post(
                "/api/share/links",
                json={"title": "Dup", "slug": "demich-visit-nov-14", "asset_ids": [a_portrait]},
            )
            assert dup_resp.status_code == 400

            # 3. Serve DIRECTLY from OCI Read-Only Standby (empty catalog.db, ZERO originals!)
            oci_page = oci_client.get("/s/demich-visit-nov-14")
            assert oci_page.status_code == 200
            assert 'data-theme="paper"' in oci_page.text
            assert "Demich Visit - Nov 14" in oci_page.text
            assert "Tap the heart on any photos" in oci_page.text
            assert f'og:image" content="https://mirrormere.app/s/demich-visit-nov-14/og.jpg?v={bver}"' in oci_page.text
            assert "/s/demich-visit-nov-14/download.zip" in oci_page.text
            assert "/s/demich-visit-nov-14/beacon" in oci_page.text

            # Tiered WebP with immutable Cloudflare cache header served straight from OCI
            w640 = oci_client.get(f"/s/demich-visit-nov-14/media/{a_portrait}?tier=640&v={bver}")
            assert w640.status_code == 200
            assert w640.headers["content-type"] == "image/webp"
            assert "immutable" in w640.headers["cache-control"]
            assert "public" in w640.headers["cache-control"]

            w2560 = oci_client.get(f"/s/demich-visit-nov-14/media/{a_land}?tier=2560&v={bver}")
            assert w2560.status_code == 200
            assert w2560.headers["content-type"] == "image/webp"

            # OpenGraph 1200x630 cover JPEG served from OCI
            og_resp = oci_client.get("/s/demich-visit-nov-14/og.jpg")
            assert og_resp.status_code == 200
            assert og_resp.headers["content-type"] == "image/jpeg"
            with Image.open(io.BytesIO(og_resp.content)) as og_img:
                assert og_img.size == (1200, 630)

            # Full Download All (.zip) served directly from OCI pre-rendered bundle!
            zip_resp = oci_client.get("/s/demich-visit-nov-14/download.zip")
            assert zip_resp.status_code == 200
            assert zip_resp.headers["content-type"] == "application/zip"
            with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
                names = set(zf.namelist())
                assert "portrait.jpg" in names
                assert "landscape.jpg" in names

            # Video Range streaming (206 Partial Content) from OCI
            v_range = oci_client.get(
                f"/s/demich-visit-nov-14/media/{a_video}?tier=video&v={bver}",
                headers={"Range": "bytes=0-63"},
            )
            assert v_range.status_code == 206
            assert v_range.headers["content-type"] == "video/mp4"
            assert v_range.headers["content-range"].startswith("bytes 0-63/")
            assert len(v_range.content) == 64

            # 4. Guest favorites & view beacon routed to Homelab primary
            beacon_resp = client.post("/s/demich-visit-nov-14/beacon")
            assert beacon_resp.status_code == 204

            fav1 = client.post(
                "/s/demich-visit-nov-14/favorites",
                json={"asset_id": a_portrait, "visitor_name": "Mom"},
            )
            assert fav1.status_code == 200
            assert fav1.json()["favorited"] is True
            assert fav1.json()["count"] == 1
            assert "mm_share_visitor" in fav1.cookies

            fav_get = client.get("/s/demich-visit-nov-14/favorites")
            assert fav_get.status_code == 200
            assert a_portrait in fav_get.json()["mine"]
            assert fav_get.json()["visitor_name"] == "Mom"

            owner_favs = client.get(f"/api/share/links/{link['id']}/favorites")
            assert owner_favs.status_code == 200
            assert owner_favs.json()["total_favorites"] == 1
            assert owner_favs.json()["items"][0]["asset_id"] == a_portrait
            assert owner_favs.json()["items"][0]["visitors"] == ["Mom"]

            # 5. Password-protected album NEVER exposes og.jpg (403) or og:image
            pw_resp = client.post(
                "/api/share/links",
                json={
                    "title": "Locked Vault",
                    "asset_ids": [a_portrait],
                    "password": "my-secret-password",
                },
            )
            assert pw_resp.status_code == 200
            pw_tok = pw_resp.json()["token"]
            assert oci_client.get(f"/s/{pw_tok}/og.jpg").status_code == 403
            assert "og:image" not in oci_client.get(f"/s/{pw_tok}").text

            # 6. Revoking on primary IMMEDIATELY purges media & returns 410 Gone on OCI standby!
            # First verify QR SVG, scrolling hero, share sheet, /about link, and subset ZIP on OCI
            assert "hero-reel-ctrl" in oci_page.text
            assert 'id="share-sheet"' in oci_page.text
            assert 'id="layout-stream"' in oci_page.text
            assert 'href="/about"' in oci_page.text

            qr_resp = oci_client.get("/s/demich-visit-nov-14/qr.svg")
            assert qr_resp.status_code == 200
            assert "image/svg+xml" in qr_resp.headers["content-type"]
            assert "<svg" in qr_resp.text

            qr_photo_resp = oci_client.get(f"/s/demich-visit-nov-14/qr.svg?photo={a_portrait}")
            assert qr_photo_resp.status_code == 200
            assert "<svg" in qr_photo_resp.text

            # Subset Favorites ZIP (?assets=...) strictly includes only requested shared assets
            fav_zip = oci_client.get(f"/s/demich-visit-nov-14/download.zip?assets={a_portrait},999999")
            assert fav_zip.status_code == 200
            assert "_favorites.zip" in fav_zip.headers["content-disposition"]
            with zipfile.ZipFile(io.BytesIO(fav_zip.content)) as zf:
                assert set(zf.namelist()) == {"portrait.jpg"}

            rev = client.delete(f"/api/share/links/{link['id']}")
            assert rev.status_code == 200
            # Revoking removes the vanity slug from _slugs.json and marks the token bundle 410 Gone
            assert oci_client.get(f"/s/{link['token']}").status_code == 410
            assert oci_client.get(f"/s/{link['token']}/media/{a_portrait}?tier=640").status_code == 410
            assert oci_client.get(f"/s/{link['token']}/download.zip").status_code == 410
            assert oci_client.get("/s/demich-visit-nov-14").status_code == 404
            assert client.get("/s/demich-visit-nov-14").status_code == 410
    finally:
        db.close()
        standby_db.close()


def test_public_homepage_screenshots_and_remote_root_behavior(tmp_path: Path) -> None:
    """Verify /about, /home, /site/* assets, and remote root (unauthenticated -> homepage, authenticated -> SPA)."""
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    fake_static = tmp_path / "static"
    fake_static.mkdir(parents=True, exist_ok=True)
    (fake_static / "index.html").write_text("<html><body>MIRRORMERE_SPA_ROOT</body></html>", encoding="utf-8")

    app = create_app(
        config=cfg,
        db=db,
        extra_allowed_hosts=("mirrormere.app",),
        allow_test_hosts=True,
        static_dir=fake_static,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        pipeline_sse_interval_sec=0,
        use_keyring=False,
    )

    try:
        with TestClient(app) as client:
            # 1. /about and /home always render the public Mirrormere homepage without auth
            for path in ("/about", "/home"):
                res = client.get(path, headers={"Host": "mirrormere.app"})
                assert res.status_code == 200
                assert "https://github.com/MattyGPT/mirrormere" in res.text
                assert "/site/screenshots/01-timeline-grid.png" in res.text
                assert "/site/screenshots/05-share-gallery.png" in res.text
                assert "/site/screenshots/06-share-sheet-lightbox.png" in res.text
                assert "/site/screenshots/07-hybrid-search.png" in res.text
                assert "/site/screenshots/08-mobile-companion.png" in res.text
                assert 'id="feature-modal"' in res.text
                assert 'data-feature="sharing"' in res.text
                assert 'href="/app"' in res.text

            # 2. All 8 public showcase screenshots & logo serve cleanly; invalid paths return 404
            for ss_name in (
                "01-timeline-grid.png",
                "02-loupe-editor.png",
                "03-world-map.png",
                "04-photobook-builder.png",
                "05-share-gallery.png",
                "06-share-sheet-lightbox.png",
                "07-hybrid-search.png",
                "08-mobile-companion.png",
            ):
                ss = client.get(f"/site/screenshots/{ss_name}", headers={"Host": "mirrormere.app"})
                assert ss.status_code == 200, f"Expected 200 for {ss_name}"
                assert ss.headers["content-type"] == "image/png"
            assert client.get("/site/screenshots/not-real.png", headers={"Host": "mirrormere.app"}).status_code == 404

            logo = client.get("/site/logo.svg", headers={"Host": "mirrormere.app"})
            assert logo.status_code == 200
            assert "image/svg+xml" in logo.headers["content-type"]
            assert "<svg" in logo.text

            # 3. Localhost / serves SPA directly
            local_root = client.get("/", headers={"Host": "127.0.0.1:8742"})
            assert local_root.status_code == 200
            assert "MIRRORMERE_SPA_ROOT" in local_root.text

            # 4. Unauthenticated remote / serves public homepage; /app serves SPA for sign-in
            remote_root_anon = client.get("/", headers={"Host": "mirrormere.app"})
            assert remote_root_anon.status_code == 200
            assert "https://github.com/MattyGPT/mirrormere" in remote_root_anon.text

            remote_app = client.get("/app", headers={"Host": "mirrormere.app"})
            assert remote_app.status_code == 200
            assert "MIRRORMERE_SPA_ROOT" in remote_app.text

            # 5. Once authenticated on mirrormere.app, / serves the SPA directly!
            #    (Bootstrap initial owner account on loopback, then sign in on mirrormere.app.)
            st = client.get("/api/auth/status", headers={"Host": "127.0.0.1:8742"}).json()
            setup = client.post(
                "/api/auth/setup",
                headers={"Host": "127.0.0.1:8742", "X-Mirrormere-CSRF": st["csrf_token"]},
                json={"username": "matt", "display_name": "Matt", "password": "super-secret-password-123"},
            )
            assert setup.status_code == 200

            login = client.post(
                "/api/auth/login",
                headers={"Host": "mirrormere.app", "X-Mirrormere-CSRF": st["csrf_token"]},
                json={"username": "matt", "password": "super-secret-password-123"},
            )
            assert login.status_code == 200

            remote_root_authed = client.get("/", headers={"Host": "mirrormere.app"})
            assert remote_root_authed.status_code == 200
            assert "MIRRORMERE_SPA_ROOT" in remote_root_authed.text
    finally:
        db.close()
