"""Comprehensive tests for Mirrormere FastAPI server, security/CSRF, media Range, SSE, theme, and CLI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.events import EventHub, format_sse_message
from mirrormere.api.security import CSRF_HEADER, validate_bind_host
from mirrormere.api.theme import OmarchyThemeWatcher, load_theme, parse_omarchy_colors_toml
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_app(
    tmp_path: Path,
    *,
    theme_dir: Path | None = None,
    static_dir: Path | None = None,
    allowed_ports: tuple[int, ...] | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=theme_dir or (tmp_path / "no-omarchy-theme"),
        enable_theme_watcher=False,
        allow_hyprctl=False,
        static_dir=static_dir,
        use_keyring=False,
        probe_llama_in_status=False,
        allowed_ports=allowed_ports,
    )
    return app, cfg, db


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    file_size: int = 1024,
    captured_at_utc: str = "2025-07-04T12:00:00Z",
    year: int = 2025,
    month: int = 7,
    day: int = 4,
    duration_ms: int | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    with db.write_tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, duration_ms,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1700000000000000000,
                    1920, 1080, 1.7778, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                library_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext.lower(),
                media_type,
                mime_type,
                file_size,
                duration_ms,
                captured_at_utc,
                year,
                month,
                day,
            ),
        )
        asset_id = int(cur.fetchone()["id"])
        assets_q.sync_asset_search_doc(conn, asset_id)
    return asset_id


def test_bind_host_validation() -> None:
    validate_bind_host("127.0.0.1")
    validate_bind_host("localhost")
    validate_bind_host("::1")

    with pytest.raises(ValueError, match="non-loopback"):
        validate_bind_host("0.0.0.0")

    with pytest.raises(ValueError, match="bearer token"):
        validate_bind_host("0.0.0.0", allow_remote=True, bearer_token="short")

    validate_bind_host(
        "0.0.0.0",
        allow_remote=True,
        bearer_token="a-very-strong-token-for-remote-mode",
    )


def test_security_csrf_host_and_origin_enforcement(tmp_path: Path) -> None:
    app, _, db = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            # 1. Spoofed Host blocked (anti-DNS-rebinding)
            bad_host = client.get("/api/bootstrap", headers={"Host": "evil.example.com:8742"})
            assert bad_host.status_code == 403

            bad_host_suffix = client.get(
                "/api/bootstrap", headers={"Host": "127.0.0.1.evil.com:8742"}
            )
            assert bad_host_suffix.status_code == 403

            # 2. Valid bootstrap returns CSRF token
            boot = client.get("/api/bootstrap")
            assert boot.status_code == 200
            data = boot.json()
            assert data["app_name"] == "Mirrormere"
            assert data["offline_mode"] is False
            csrf_token = data["csrf_token"]
            assert isinstance(csrf_token, str) and len(csrf_token) >= 20

            # 3. Missing CSRF token on mutating /api/* returns 403
            no_csrf = client.patch("/api/settings", json={"updates": {"offline_mode": "true"}})
            assert no_csrf.status_code == 403

            # 4. Invalid CSRF token returns 403
            wrong_csrf = client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers={CSRF_HEADER: "totally-wrong-token"},
            )
            assert wrong_csrf.status_code == 403

            # 5. Spoofed Origin header returns 403 even with valid CSRF token
            bad_origin = client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers={CSRF_HEADER: csrf_token, "Origin": "https://attacker.evil"},
            )
            assert bad_origin.status_code == 403

            null_origin = client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers={CSRF_HEADER: csrf_token, "Origin": "null"},
            )
            assert null_origin.status_code == 403

            # 6. Cross-site Sec-Fetch-Site returns 403 even with valid CSRF token
            bad_sfs = client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers={CSRF_HEADER: csrf_token, "Sec-Fetch-Site": "cross-site"},
            )
            assert bad_sfs.status_code == 403

            # 7. Valid CSRF + same-origin succeeds
            ok = client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers={
                    CSRF_HEADER: csrf_token,
                    "Origin": "http://127.0.0.1:8742",
                    "Sec-Fetch-Site": "same-origin",
                },
            )
            assert ok.status_code == 200
            assert ok.json()["settings"]["offline_mode"] == "true"
    finally:
        db.close()


def test_omarchy_theme_parsing_and_fallback(tmp_path: Path) -> None:
    # Missing theme dir -> crisp Tokyo Night dark fallback
    missing_theme = load_theme(tmp_path / "missing", allow_hyprctl=False)
    assert missing_theme.source == "fallback_tokyo_night"
    assert missing_theme.tokens.bg == "#1a1b26"
    assert missing_theme.tokens.fg == "#c0caf5"
    assert missing_theme.tokens.accent == "#7aa2f7"
    assert missing_theme.tokens.radius_px == 6

    # Modern Omarchy colors.toml + hyprland.conf rounding
    theme_dir = tmp_path / "omarchy-theme"
    theme_dir.mkdir()
    (theme_dir / "colors.toml").write_text(
        """
mode = "dark"
background = "#10141c"
lighter_background = "#1c2330"
foreground = "#e6edf3"
muted = "#7d8590"
accent = "#58a6ff"
selection = "#2d3b52"
red = "#f85149"
yellow = "#d29922"
green = "#3fb950"
""".strip(),
        encoding="utf-8",
    )
    (theme_dir / "hyprland.conf").write_text("decoration {\n  rounding = 10\n}\n", encoding="utf-8")

    parsed = load_theme(theme_dir, allow_hyprctl=False)
    assert parsed.source == "omarchy"
    assert parsed.tokens.bg == "#10141c"
    assert parsed.tokens.bg_elevated == "#1c2330"
    assert parsed.tokens.fg == "#e6edf3"
    assert parsed.tokens.accent == "#58a6ff"
    assert parsed.tokens.danger == "#f85149"
    assert parsed.tokens.warning == "#d29922"
    assert parsed.tokens.success == "#3fb950"
    assert parsed.tokens.radius_px == 10

    # ANSI color0..color8 format compatibility
    ansi_colors = tmp_path / "ansi.toml"
    ansi_colors.write_text(
        """
background = "#282828"
foreground = "#ebdbb2"
color0 = "#3c3836"
color1 = "#cc241d"
color2 = "#98971a"
color3 = "#d79921"
color4 = "#458588"
color8 = "#928374"
""".strip(),
        encoding="utf-8",
    )
    ansi_theme = parse_omarchy_colors_toml(ansi_colors, radius_px=4)
    assert ansi_theme.source == "omarchy"
    assert ansi_theme.tokens.bg == "#282828"
    assert ansi_theme.tokens.bg_elevated == "#3c3836"
    assert ansi_theme.tokens.accent == "#458588"
    assert ansi_theme.tokens.danger == "#cc241d"
    assert ansi_theme.tokens.success == "#98971a"
    assert ansi_theme.tokens.warning == "#d79921"
    assert ansi_theme.tokens.radius_px == 4


def test_library_crud_scan_and_assets_api(tmp_path: Path) -> None:
    app, _, db = _make_app(tmp_path)
    photos_dir = tmp_path / "photos_ro"
    photos_dir.mkdir()
    sample_file = photos_dir / "IMG_0001.jpg"
    sample_file.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    # Make directory read-only to confirm API never writes to source libraries
    photos_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Non-existent library rejected
            bad_lib = client.post(
                "/api/libraries",
                json={"name": "Missing", "root_path": str(tmp_path / "does-not-exist")},
                headers=headers,
            )
            assert bad_lib.status_code == 400

            # Register read-only library
            created = client.post(
                "/api/libraries",
                json={"name": "Family", "root_path": str(photos_dir)},
                headers=headers,
            )
            assert created.status_code == 201
            lib = created.json()
            assert lib["name"] == "Family"
            assert lib["root_path"] == str(photos_dir.resolve())
            assert lib["is_read_only"] is True
            lib_id = lib["id"]

            # Duplicate library path -> 409
            dup = client.post(
                "/api/libraries",
                json={"name": "Dup", "root_path": str(photos_dir)},
                headers=headers,
            )
            assert dup.status_code == 409

            # List libraries
            libs = client.get("/api/libraries").json()
            assert len(libs) == 1 and libs[0]["id"] == lib_id

            # Explicit scan trigger
            scan_resp = client.post(f"/api/libraries/{lib_id}/scan", headers=headers)
            assert scan_resp.status_code == 200
            assert scan_resp.json()["status"] == "queued"

            # Insert two assets to test listing, buckets, detail, and PATCH
            a1 = _insert_asset(
                db,
                lib_id,
                rel_path="2025/sunset.jpg",
                captured_at_utc="2025-07-04T19:00:00Z",
                year=2025,
                month=7,
                day=4,
            )
            a2 = _insert_asset(
                db,
                lib_id,
                rel_path="2024/clip.mp4",
                media_type="video",
                mime_type="video/mp4",
                captured_at_utc="2024-12-25T10:00:00Z",
                year=2024,
                month=12,
                day=25,
                duration_ms=12500,
            )

            # List assets newest-first
            listed = client.get("/api/assets?limit=1")
            assert listed.status_code == 200
            page1 = listed.json()
            assert page1["total_count"] == 2
            assert len(page1["items"]) == 1
            assert page1["items"][0]["id"] == a1
            assert page1["next_cursor"] is not None

            page2 = client.get(f"/api/assets?limit=1&cursor={page1['next_cursor']}").json()
            assert len(page2["items"]) == 1
            assert page2["items"][0]["id"] == a2
            assert page2["items"][0]["duration_sec"] == 12.5
            assert page2["next_cursor"] is None

            # Timeline buckets
            buckets = client.get("/api/assets/timeline-buckets").json()["buckets"]
            assert buckets == [
                {"year": 2025, "month": 7, "count": 1},
                {"year": 2024, "month": 12, "count": 1},
            ]

            # Asset detail
            detail = client.get(f"/api/assets/{a1}")
            assert detail.status_code == 200
            assert detail.json()["filename"] == "sunset.jpg"
            assert detail.json()["loupe_url"] == f"/media/proxy/{a1}/loupe_2560"

            # PATCH rating, flag, user_caption (and verify FTS search matches new caption)
            patched = client.patch(
                f"/api/assets/{a1}",
                json={"rating": 5, "flag": "pick", "user_caption": "Golden Alps panorama"},
                headers=headers,
            )
            assert patched.status_code == 200
            pdata = patched.json()
            assert pdata["rating"] == 5
            assert pdata["flag"] == "pick"
            assert pdata["user_caption"] == "Golden Alps panorama"

            search = client.get("/api/assets?q=panorama&min_rating=4&flag=pick").json()
            assert search["total_count"] == 1
            assert search["items"][0]["id"] == a1

            # Pipeline lane pause/resume & VLM retag
            retag = client.post(f"/api/pipeline/vlm/retag/{a1}", headers=headers)
            assert retag.status_code == 200
            assert retag.json()["status"] == "queued"

            paused = client.post("/api/pipeline/lanes/vlm_local/pause", headers=headers)
            assert paused.status_code == 200
            vlm_lane = next(item for item in paused.json()["lanes"] if item["lane"] == "vlm_local")
            assert vlm_lane["state"] == "paused_user"

            resumed = client.post("/api/pipeline/lanes/vlm_local/resume", headers=headers)
            assert resumed.status_code == 200
            vlm_lane2 = next(item for item in resumed.json()["lanes"] if item["lane"] == "vlm_local")
            assert vlm_lane2["state"] == "running"

            # Delete library removes catalog rows without touching files on disk
            deleted = client.delete(f"/api/libraries/{lib_id}", headers=headers)
            assert deleted.status_code == 204
            assert sample_file.exists()
    finally:
        photos_dir.chmod(stat.S_IRWXU)
        db.close()


def test_settings_hot_reload_aliases_and_write_only_secret_masking(tmp_path: Path) -> None:
    app, _, db = _make_app(tmp_path)
    raw_secret = "AIzaSySuperSecretTestKey9988776655"
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Initial GET settings mirrors aliases cleanly
            s0 = client.get("/api/settings")
            assert s0.status_code == 200
            d0 = s0.json()
            assert d0["settings_version"] == 1
            assert d0["settings"]["llama_base_url"] == "http://127.0.0.1:1234"
            assert d0["settings"]["vlm_base_url"] == "http://127.0.0.1:1234"
            assert d0["settings"]["xmp_export_default_mode"] == "export_bundle"
            assert d0["settings"]["cloud_model_reasoning"] == "gemini-4-neon"
            assert d0["settings"]["cloud_model_image"] == "gemini-nano-banana-3"
            assert d0["secrets"]["gemini_api_key"] == {"configured": False, "hint": None}

            # PATCH frontend alias keys -> bumps settings_version and syncs DB keys too
            p1 = client.patch(
                "/api/settings",
                json={
                    "updates": {
                        "llama_base_url": "http://127.0.0.1:2345",
                        "xmp_export_default_mode": "sidecar_tree",
                        "cloud_model_reasoning": "gemini-4-carbon",
                        "vlm_backfill_model": "qwen/qwen3.5-4b",
                    }
                },
                headers=headers,
            )
            assert p1.status_code == 200
            d1 = p1.json()
            assert d1["settings_version"] == 2
            assert d1["settings"]["llama_base_url"] == "http://127.0.0.1:2345"
            assert d1["settings"]["vlm_base_url"] == "http://127.0.0.1:2345"
            assert d1["settings"]["xmp_export_mode"] == "sidecar_tree"
            assert d1["settings"]["cloud_model_default"] == "gemini-4-carbon"
            assert d1["settings"]["vlm_pinned_model"] == "qwen/qwen3.5-4b"

            # PUT write-only Gemini API key -> NEVER echoes raw key
            put_secret = client.put(
                "/api/settings/secrets/gemini-api-key",
                json={"api_key": raw_secret},
                headers=headers,
            )
            assert put_secret.status_code == 200
            assert raw_secret not in put_secret.text
            assert put_secret.json() == {"configured": True, "hint": "...6655"}

            # Subsequent GET /api/settings -> NEVER contains raw key
            s1 = client.get("/api/settings")
            assert s1.status_code == 200
            assert raw_secret not in s1.text
            assert s1.json()["secrets"]["gemini_api_key"] == {
                "configured": True,
                "hint": "...6655",
            }

            # DELETE clears secret cleanly
            del_secret = client.delete(
                "/api/settings/secrets/gemini-api-key",
                headers=headers,
            )
            assert del_secret.status_code == 200
            assert del_secret.json() == {"configured": False, "hint": None}
            assert client.get("/api/settings").json()["secrets"]["gemini_api_key"] == {
                "configured": False,
                "hint": None,
            }

            # GeoNames status endpoint
            geo = client.get("/api/settings/geonames/status")
            assert geo.status_code == 200
            assert geo.json()["installed"] is False
    finally:
        db.close()


def test_local_ai_probe_mocked_httpx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _, db = _make_app(tmp_path)

    mock_payload = {
        "object": "list",
        "data": [
            {
                "id": "qwen/qwen4-35b-a3b",
                "status": {"value": "loaded"},
                "architecture": {"input_modalities": ["text", "image"]},
            },
            {
                "id": "granite-4.2-8b",
                "status": {"value": "unloaded"},
                "architecture": {"input_modalities": ["text"]},
            },
        ],
    }

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            if "9999" in url:
                raise httpx.ConnectError("Connection refused")
            return httpx.Response(200, json=mock_payload, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            resp = client.post(
                "/api/settings/local-ai/probe",
                json={"base_url": "http://127.0.0.1:1234"},
                headers=headers,
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["reachable"] is True
            assert body["error"] is None
            assert body["models"] == [
                {"id": "qwen/qwen4-35b-a3b", "loaded": True, "is_vision": True},
                {"id": "granite-4.2-8b", "loaded": False, "is_vision": False},
            ]

            down = client.post(
                "/api/settings/local-ai/probe",
                json={"base_url": "http://127.0.0.1:9999"},
                headers=headers,
            )
            assert down.status_code == 200
            assert down.json()["reachable"] is False
            assert down.json()["models"] == []
            assert "refused" in (down.json()["error"] or "").lower()
    finally:
        db.close()


def test_patch_vlm_settings_resets_vlm_local_circuit_breaker(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    try:
        with db.write_tx() as wconn:
            # Put vlm_local into paused_circuit_breaker / open with a delayed transient job
            wconn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'paused_circuit_breaker',
                    circuit_state = 'open',
                    circuit_open_until = 9999999999999,
                    consecutive_failures = 6
                WHERE lane = 'vlm_local'
                """
            )
            wconn.execute(
                """
                INSERT INTO jobs (
                    lane, job_type, priority, dedupe_key, payload_json,
                    status, attempts, max_attempts, run_after, error_code, last_error
                )
                VALUES (
                    'vlm_local', 'vlm_tag', 50, 'vlm_cb_reset:1', '{}',
                    'queued', 0, 5, 9999999999999, 'LLAMA_MODEL_MISMATCH', 'No model loaded'
                )
                """
            )

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Patching an unrelated setting must NOT reset the vlm_local circuit breaker
            r_other = client.patch(
                "/api/settings",
                json={"updates": {"proxy_cache_max_gib": "25"}},
                headers=headers,
            )
            assert r_other.status_code == 200
            with db.read_conn() as rconn:
                lane_row = rconn.execute(
                    "SELECT state, circuit_state, circuit_open_until, consecutive_failures "
                    "FROM pipeline_lanes WHERE lane = 'vlm_local'"
                ).fetchone()
                assert lane_row["state"] == "paused_circuit_breaker"
                assert lane_row["circuit_state"] == "open"
                assert lane_row["consecutive_failures"] == 6

            # 2. Patching VLM settings (e.g. Apply Overnight Preset) immediately resets circuit breaker
            r_vlm = client.patch(
                "/api/settings",
                json={
                    "updates": {
                        "vlm_backfill_policy": "fast_overnight",
                        "vlm_backfill_model": "qwen/qwen3.5-4b",
                        "vlm_allow_model_swap": "true",
                    }
                },
                headers=headers,
            )
            assert r_vlm.status_code == 200
            with db.read_conn() as rconn:
                lane_row = rconn.execute(
                    "SELECT state, circuit_state, circuit_open_until, consecutive_failures "
                    "FROM pipeline_lanes WHERE lane = 'vlm_local'"
                ).fetchone()
                assert lane_row["state"] == "running"
                assert lane_row["circuit_state"] == "closed"
                assert lane_row["circuit_open_until"] is None
                assert lane_row["consecutive_failures"] == 0

                job_row = rconn.execute(
                    "SELECT run_after FROM jobs WHERE dedupe_key = 'vlm_cb_reset:1'"
                ).fetchone()
                assert int(job_row["run_after"]) == 0

            # 3. Respect explicit manual user pause (do not override paused_user)
            with db.write_tx() as wconn:
                wconn.execute(
                    "UPDATE pipeline_lanes SET state = 'paused_user' WHERE lane = 'vlm_local'"
                )
            r_vlm2 = client.patch(
                "/api/settings",
                json={"updates": {"llama_base_url": "http://127.0.0.1:1234"}},
                headers=headers,
            )
            assert r_vlm2.status_code == 200
            with db.read_conn() as rconn:
                lane_row = rconn.execute(
                    "SELECT state FROM pipeline_lanes WHERE lane = 'vlm_local'"
                ).fetchone()
                assert lane_row["state"] == "paused_user"
    finally:
        db.close()


def test_media_http_range_proxy_and_anti_traversal(tmp_path: Path) -> None:
    app, cfg, db = _make_app(tmp_path)
    lib_dir = tmp_path / "library"
    lib_dir.mkdir()
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP SECRET DATA", encoding="utf-8")

    # Synthetic MP4 payload (256 deterministic bytes)
    video_bytes = bytes(range(256))
    video_file = lib_dir / "clip.mp4"
    video_file.write_bytes(video_bytes)

    # Escaping symlink inside library
    escape_link = lib_dir / "escape.mp4"
    escape_link.symlink_to(outside_secret)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            lib_resp = client.post(
                "/api/libraries",
                json={"name": "MediaLib", "root_path": str(lib_dir)},
                headers={CSRF_HEADER: csrf},
            )
            assert lib_resp.status_code == 201
            lib_id = lib_resp.json()["id"]

            vid_id = _insert_asset(
                db,
                lib_id,
                rel_path="clip.mp4",
                media_type="video",
                mime_type="video/mp4",
                file_size=len(video_bytes),
            )
            trav_id = _insert_asset(
                db,
                lib_id,
                rel_path="../outside_secret.txt",
                media_type="photo",
                mime_type="text/plain",
                file_size=15,
            )
            symlink_id = _insert_asset(
                db,
                lib_id,
                rel_path="escape.mp4",
                media_type="video",
                mime_type="video/mp4",
                file_size=15,
            )

            # 1. Full GET -> 200 OK with Accept-Ranges
            full = client.get(f"/media/original/{vid_id}")
            assert full.status_code == 200
            assert full.headers["accept-ranges"] == "bytes"
            assert full.content == video_bytes

            # 2. Byte range start-end -> 206 Partial Content
            r1 = client.get(f"/media/original/{vid_id}", headers={"Range": "bytes=10-25"})
            assert r1.status_code == 206
            assert r1.headers["content-range"] == "bytes 10-25/256"
            assert r1.headers["accept-ranges"] == "bytes"
            assert r1.content == video_bytes[10:26]

            # 3. Open-ended range start- -> 206 Partial Content
            r2 = client.get(f"/media/original/{vid_id}", headers={"Range": "bytes=240-"})
            assert r2.status_code == 206
            assert r2.headers["content-range"] == "bytes 240-255/256"
            assert r2.content == video_bytes[240:]

            # 4. Suffix range -N -> 206 Partial Content
            r3 = client.get(f"/media/original/{vid_id}", headers={"Range": "bytes=-12"})
            assert r3.status_code == 206
            assert r3.headers["content-range"] == "bytes 244-255/256"
            assert r3.content == video_bytes[-12:]

            # 5. Unsatisfiable range -> 416
            r4 = client.get(f"/media/original/{vid_id}", headers={"Range": "bytes=999-1024"})
            assert r4.status_code == 416
            assert r4.headers["content-range"] == "bytes */256"

            # 6. Path traversal & symlink escape both blocked with 403
            assert client.get(f"/media/original/{trav_id}").status_code == 403
            assert client.get(f"/media/original/{symlink_id}").status_code == 403

            # 7. Cached WebP proxy serves with immutable Cache-Control
            proxy_rel = f"micro_320/{vid_id % 256:02x}/{vid_id}.webp"
            proxy_abs = cfg.proxies_dir / proxy_rel
            proxy_abs.parent.mkdir(parents=True, exist_ok=True)
            proxy_abs.write_bytes(b"RIFF\x12\x00\x00\x00WEBPVP8 ")
            with db.write_tx() as conn:
                conn.execute(
                    """
                    INSERT INTO asset_proxies (
                        asset_id, tier, rel_path, format, width, height, byte_size, source_mtime_ns
                    )
                    VALUES (?, 'micro_320', ?, 'webp', 320, 180, 16, 1700000000000000000)
                    """,
                    (vid_id, proxy_rel),
                )

            proxy_resp = client.get(f"/media/proxy/{vid_id}/micro_320")
            assert proxy_resp.status_code == 200
            assert proxy_resp.headers["content-type"].startswith("image/webp")
            assert proxy_resp.headers["cache-control"] == "private, max-age=86400"
            assert "public" not in proxy_resp.headers["cache-control"]

            versioned_resp = client.get(f"/media/proxy/{vid_id}/micro_320?v=1")
            assert versioned_resp.status_code == 200
            assert versioned_resp.headers["cache-control"] == "private, max-age=31536000, immutable"

            # Invalid proxy tier -> 400
            assert client.get(f"/media/proxy/{vid_id}/bogus_tier").status_code == 400
    finally:
        db.close()


def test_spa_static_fallback_does_not_shadow_api_404(tmp_path: Path) -> None:
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html><body>Mirrormere SPA</body></html>", encoding="utf-8")

    app, _, db = _make_app(tmp_path, static_dir=static_dir)
    try:
        with TestClient(app) as client:
            root = client.get("/")
            assert root.status_code == 200
            assert "Mirrormere SPA" in root.text

            spa_route = client.get("/settings/local-ai")
            assert spa_route.status_code == 200
            assert "Mirrormere SPA" in spa_route.text

            api_404 = client.get("/api/does-not-exist")
            assert api_404.status_code == 404
            media_404 = client.get("/media/does-not-exist")
            assert media_404.status_code == 404
    finally:
        db.close()


@pytest.mark.asyncio
async def test_sse_event_hub_publish_and_format() -> None:
    hub = EventHub()
    hub.bind_loop(asyncio.get_running_loop())

    async with hub.subscribe() as queue:
        hub.publish("settings_updated", {"settings_version": 3, "offline_mode": True})
        event_name, payload = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert event_name == "settings_updated"
        assert payload == {"settings_version": 3, "offline_mode": True}

    formatted = format_sse_message("theme_updated", {"source": "omarchy"})
    assert formatted == 'event: theme_updated\ndata: {"source":"omarchy"}\n\n'


def test_cli_status_offline_pause_scan_and_install_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(tmp_path / "config"))

    runner = CliRunner()

    # 1. status --json
    res = runner.invoke(cli_app, ["status", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["app_name"] == "Mirrormere"
    assert payload["offline_mode"] is False
    assert payload["total_assets"] == 0
    assert len(payload["pipeline"]["lanes"]) >= 8

    # 2. offline on -> cloud_optin becomes paused_offline
    res_on = runner.invoke(cli_app, ["offline", "on"])
    assert res_on.exit_code == 0, res_on.output
    st_on = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
    assert st_on["offline_mode"] is True
    cloud_lane = next(item for item in st_on["pipeline"]["lanes"] if item["lane"] == "cloud_optin")
    assert cloud_lane["state"] == "paused_offline"

    # 3. offline off -> cloud_optin resumes
    res_off = runner.invoke(cli_app, ["offline", "off"])
    assert res_off.exit_code == 0, res_off.output
    st_off = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
    assert st_off["offline_mode"] is False
    cloud_lane2 = next(item for item in st_off["pipeline"]["lanes"] if item["lane"] == "cloud_optin")
    assert cloud_lane2["state"] == "running"

    # 4. pause / resume lane
    assert runner.invoke(cli_app, ["pause", "vlm_local"]).exit_code == 0
    st_paused = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
    assert (
        next(item for item in st_paused["pipeline"]["lanes"] if item["lane"] == "vlm_local")["state"]
        == "paused_user"
    )
    assert runner.invoke(cli_app, ["resume", "vlm_local"]).exit_code == 0

    # 5. scan enqueues scan_dir
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    scan_res = runner.invoke(cli_app, ["scan", str(lib_dir), "--name", "Archive"])
    assert scan_res.exit_code == 0, scan_res.output
    st_scanned = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
    assert len(st_scanned["libraries"]) == 1
    assert st_scanned["libraries"][0]["name"] == "Archive"
    assert st_scanned["pipeline"]["counts"]["queued"] >= 1

    # 6. install-desktop into isolated XDG dir
    xdg_dir = tmp_path / "xdg_share"
    inst = runner.invoke(cli_app, ["install-desktop", "--xdg-data-home", str(xdg_dir)])
    assert inst.exit_code == 0, inst.output
    desktop_file = xdg_dir / "applications" / "mirrormere.desktop"
    icon_file = xdg_dir / "icons" / "hicolor" / "scalable" / "apps" / "mirrormere.svg"
    assert desktop_file.is_file()
    assert icon_file.is_file()
    assert "StartupWMClass=Mirrormere" in desktop_file.read_text(encoding="utf-8")

    # 7. serve refuses 0.0.0.0 without --allow-remote + bearer token
    bad_serve = runner.invoke(cli_app, ["serve", "--host", "0.0.0.0"])
    assert bad_serve.exit_code == 2
    assert not os.path.exists(lib_dir / "should-not-exist")


def test_omarchy_theme_watcher_live_update_and_graceful_disable(tmp_path: Path) -> None:
    import threading

    # Missing dir disables gracefully
    missing_watcher = OmarchyThemeWatcher(
        on_change=lambda _t: None,
        theme_dir=tmp_path / "nonexistent-theme",
        allow_hyprctl=False,
    )
    assert missing_watcher.start() is False
    assert missing_watcher.is_running is False

    # Existing dir emits theme_updated on colors.toml change
    theme_dir = tmp_path / "live-theme"
    theme_dir.mkdir()
    colors_file = theme_dir / "colors.toml"
    colors_file.write_text('background = "#111111"\nforeground = "#eeeeee"\naccent = "#00ff00"\n', encoding="utf-8")

    received: list[Any] = []
    fired = threading.Event()

    def _on_theme(theme: Any) -> None:
        received.append(theme)
        fired.set()

    watcher = OmarchyThemeWatcher(on_change=_on_theme, theme_dir=theme_dir, allow_hyprctl=False)
    assert watcher.start() is True
    try:
        colors_file.write_text(
            'background = "#222233"\nforeground = "#ffffff"\naccent = "#ff5500"\n',
            encoding="utf-8",
        )
        assert fired.wait(timeout=3.0), "Expected watchdog to detect colors.toml update"
        assert received[-1].source == "omarchy"
        assert received[-1].tokens.accent == "#ff5500"
    finally:
        watcher.stop()
        assert watcher.is_running is False


def test_media_proxy_on_demand_generation(tmp_path: Path) -> None:
    from PIL import Image

    app, _, db = _make_app(tmp_path)
    lib_dir = tmp_path / "img_lib"
    lib_dir.mkdir()
    img_path = lib_dir / "sample.jpg"
    Image.new("RGB", (640, 480), color=(42, 128, 220)).save(img_path, format="JPEG")

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            lib_resp = client.post(
                "/api/libraries",
                json={"name": "ImgLib", "root_path": str(lib_dir)},
                headers={CSRF_HEADER: csrf},
            )
            assert lib_resp.status_code == 201
            lib_id = lib_resp.json()["id"]
            asset_id = _insert_asset(
                db,
                lib_id,
                rel_path="sample.jpg",
                media_type="photo",
                mime_type="image/jpeg",
                file_size=img_path.stat().st_size,
            )

            # Proxy doesn't exist yet -> generated on-demand via worker.handlers.proxies.ensure_proxy
            resp = client.get(f"/media/proxy/{asset_id}/micro_320")
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("image/webp")
            assert "private" in resp.headers["cache-control"]
            assert "public" not in resp.headers["cache-control"]
            assert resp.content[:4] == b"RIFF" and resp.content[8:12] == b"WEBP"
    finally:
        db.close()


def test_concurrent_cross_process_migrations_are_race_free(tmp_path: Path) -> None:
    """Simultaneous migrations from multiple processes on a fresh DB must never collide."""
    import subprocess
    import sys

    db_path = tmp_path / "catalog.db"
    backups_dir = tmp_path / "backups"
    snippet = (
        "from pathlib import Path; "
        "from mirrormere.db.connection import Database; "
        f"db = Database(Path({str(db_path)!r})); "
        f"res = db.migrate(backups_dir=Path({str(backups_dir)!r})); "
        "db.close(); "
        "assert res.current_version >= 5"
    )

    procs = [
        subprocess.Popen(
            [sys.executable, "-c", snippet],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]

    failures: list[str] = []
    for proc in procs:
        out, err = proc.communicate(timeout=20)
        if proc.returncode != 0:
            failures.append(f"rc={proc.returncode} out={out} err={err}")
    assert not failures, f"Concurrent migration race failed: {failures}"


def test_cli_open_from_outside_repo_root_and_desktop_entry(tmp_path: Path) -> None:
    """Running the generated .desktop Exec command from outside the repo under minimal PATH succeeds."""
    import shlex
    import signal
    import socket
    import subprocess
    import time

    from mirrormere import cli as cli_mod

    # Allocate an ephemeral localhost port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    config_dir = tmp_path / "config"
    xdg_dir = tmp_path / "xdg_share"
    work_dir = tmp_path / "outside_cwd"
    work_dir.mkdir()

    minimal_env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "MIRRORMERE_DATA_DIR": str(data_dir),
        "MIRRORMERE_CACHE_DIR": str(cache_dir),
        "MIRRORMERE_CONFIG_DIR": str(config_dir),
    }

    cli_cmd = cli_mod._resolve_cli_command()
    inst = subprocess.run(
        [*cli_cmd, "install-desktop", "--xdg-data-home", str(xdg_dir)],
        cwd=work_dir,
        env=minimal_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert inst.returncode == 0, inst.stdout + inst.stderr

    desktop_file = xdg_dir / "applications" / "mirrormere.desktop"
    assert desktop_file.is_file()
    desktop_text = desktop_file.read_text(encoding="utf-8")
    assert "Terminal=false" in desktop_text
    assert "StartupWMClass=Mirrormere" in desktop_text

    exec_line = next(
        line.split("=", 1)[1].strip()
        for line in desktop_text.splitlines()
        if line.startswith("Exec=")
    )
    exec_argv = shlex.split(exec_line)
    assert exec_argv[-1] == "open"

    try:
        launch = subprocess.run(
            [*exec_argv, "--port", str(port), "--no-browser", "--wait-seconds", "15"],
            cwd=work_dir,
            env=minimal_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=25,
        )
        assert launch.returncode == 0, f"stdout={launch.stdout}\nstderr={launch.stderr}"
        assert f"http://127.0.0.1:{port}" in launch.stdout

        boot = httpx.get(f"http://127.0.0.1:{port}/api/bootstrap", timeout=3.0)
        assert boot.status_code == 200
        assert boot.json()["app_name"] == "Mirrormere"

        open_log = data_dir / "logs" / "open.log"
        assert open_log.is_file()
        assert "Mirrormere ready" in open_log.read_text(encoding="utf-8")
    finally:
        for pid_file in (data_dir / "api.pid", data_dir / "worker.lock"):
            if pid_file.is_file():
                raw = pid_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(raw), signal.SIGTERM)
        # Give spawned daemons a brief moment to terminate cleanly
        time.sleep(0.2)
        for pid_file in (data_dir / "api.pid", data_dir / "worker.lock"):
            if pid_file.is_file():
                raw = pid_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(raw), signal.SIGKILL)


def test_launch_app_window_prepends_omarchy_bin_under_minimal_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Omarchy webapp launcher receives its own bin dir in PATH even when launched with minimal PATH."""
    import subprocess

    from mirrormere import cli as cli_mod

    fake_bin_dir = tmp_path / "omarchy-bin"
    fake_bin_dir.mkdir()
    fake_launcher = fake_bin_dir / "omarchy-launch-webapp"
    fake_launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_launcher.chmod(0o755)

    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin:/bin")
    monkeypatch.setattr(cli_mod, "_find_omarchy_webapp_launcher", lambda: str(fake_launcher))

    captured: dict[str, Any] = {}

    def _fake_popen(args: list[str], **kwargs: Any) -> Any:
        captured["args"] = args
        captured["env"] = kwargs.get("env")
        return object()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)

    log_path = tmp_path / "open.log"
    used = cli_mod._launch_app_window("http://127.0.0.1:8742", log_path=log_path)
    assert used == "omarchy-launch-webapp"
    assert captured["args"] == [str(fake_launcher), "http://127.0.0.1:8742"]
    assert str(fake_bin_dir.resolve()) in captured["env"]["PATH"].split(os.pathsep)


def test_media_proxy_regenerates_missing_file_and_serves_loupe_under_sqlite_lock(
    tmp_path: Path,
) -> None:
    """On-demand loupe_2560 recovers from missing/truncated files and active SQLite write locks."""
    import sqlite3
    import threading
    import time

    from PIL import Image

    from mirrormere.db.connection import open_write_connection

    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    # Short busy_timeout to exercise write_tx retry & best-effort proxy serving quickly
    db = Database(cfg.catalog_db_path, busy_timeout_ms=50)
    db.migrate()
    app = create_app(config=cfg, db=db)

    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    img_path = lib_dir / "highres_50mp_sample.jpg"
    Image.new("RGB", (3200, 2134), color=(18, 96, 164)).save(img_path, format="JPEG", quality=85)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            lib_resp = client.post(
                "/api/libraries",
                json={"name": "Photos", "root_path": str(lib_dir)},
                headers={CSRF_HEADER: csrf},
            )
            assert lib_resp.status_code == 201
            lib_id = lib_resp.json()["id"]
            asset_id = _insert_asset(
                db,
                lib_id,
                rel_path="highres_50mp_sample.jpg",
                media_type="photo",
                mime_type="image/jpeg",
                file_size=img_path.stat().st_size,
            )

            # 1. On-demand loupe_2560 generates cleanly and returns 200 image/webp
            r1 = client.get(f"/media/proxy/{asset_id}/loupe_2560")
            assert r1.status_code == 200
            assert r1.headers["content-type"].startswith("image/webp")
            assert r1.content[:4] == b"RIFF" and r1.content[8:12] == b"WEBP"

            with db.read_conn() as rconn:
                row = rconn.execute(
                    "SELECT rel_path, width, height FROM asset_proxies WHERE asset_id = ? AND tier = 'loupe_2560'",
                    (asset_id,),
                ).fetchone()
            assert row is not None
            assert int(row["width"]) == 2560
            proxy_file = cfg.proxies_dir / str(row["rel_path"])
            assert proxy_file.is_file()

            # 2. Delete cached file while stale asset_proxies row remains -> must regenerate (not 404!)
            proxy_file.unlink()
            assert not proxy_file.exists()
            r2 = client.get(f"/media/proxy/{asset_id}/loupe_2560")
            assert r2.status_code == 200
            assert r2.headers["content-type"].startswith("image/webp")
            assert proxy_file.is_file() and proxy_file.stat().st_size > 0

            # 3. Truncate cached file to 0 bytes -> must regenerate cleanly
            proxy_file.write_bytes(b"")
            r3 = client.get(f"/media/proxy/{asset_id}/loupe_2560")
            assert r3.status_code == 200
            assert r3.content[:4] == b"RIFF" and r3.content[8:12] == b"WEBP"
            assert proxy_file.stat().st_size > 0

            # 4. Hold an exclusive SQLite write lock in another connection while regenerating loupe_2560
            #    -> must STILL serve 200 image/webp instead of crashing with HTTP 500!
            proxy_file.unlink()
            with db.write_tx() as wconn:
                wconn.execute(
                    "DELETE FROM asset_proxies WHERE asset_id = ? AND tier = 'loupe_2560'",
                    (asset_id,),
                )

            blocker: sqlite3.Connection = open_write_connection(
                cfg.catalog_db_path, busy_timeout_ms=50
            )
            try:
                blocker.execute("BEGIN IMMEDIATE")
                r4 = client.get(f"/media/proxy/{asset_id}/loupe_2560")
                assert r4.status_code == 200
                assert r4.headers["content-type"].startswith("image/webp")
                assert r4.content[:4] == b"RIFF" and r4.content[8:12] == b"WEBP"
                assert proxy_file.is_file() and proxy_file.stat().st_size > 0
            finally:
                if blocker.in_transaction:
                    blocker.execute("ROLLBACK")
                blocker.close()

            # 5. Transient write lock released mid-retry -> Database.write_tx() retries and succeeds
            transient_blocker: sqlite3.Connection = open_write_connection(
                cfg.catalog_db_path, busy_timeout_ms=20
            )
            transient_blocker.execute("BEGIN IMMEDIATE")

            def _release_soon() -> None:
                time.sleep(0.12)
                if transient_blocker.in_transaction:
                    transient_blocker.execute("ROLLBACK")
                transient_blocker.close()

            releaser = threading.Thread(target=_release_soon, daemon=True)
            releaser.start()
            with db.write_tx() as wconn:
                wconn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('lock_retry_test', '\"ok\"')"
                )
            releaser.join(timeout=2.0)
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_sse_broadcaster_publishes_on_db_transition_and_idle_when_no_subscribers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mirrormere.api.routes import pipeline as pipeline_routes
    from mirrormere.db.queries import jobs as jobs_q

    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    poll_calls = 0
    real_build = pipeline_routes.build_pipeline_status

    async def _counting_build(app_arg: Any) -> Any:
        nonlocal poll_calls
        poll_calls += 1
        return await real_build(app_arg)

    monkeypatch.setattr(pipeline_routes, "build_pipeline_status", _counting_build)

    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.04,
    )

    try:
        async with app.router.lifespan_context(app):
            hub: EventHub = app.state.event_hub
            assert hub.subscriber_count == 0

            # 1. Zero work while no SSE subscribers are connected
            await asyncio.sleep(0.15)
            assert poll_calls == 0

            # Seed one queued job before subscriber connects
            with db.write_tx() as conn:
                job_id, created = jobs_q.enqueue_job(
                    conn,
                    lane="thumbs",
                    job_type="thumb_gen",
                    dedupe_key="sse_test:thumb:1",
                )
                assert created is True

            # 2. Subscriber connects -> initial snapshot broadcasts, then idle produces zero chatter
            async with hub.subscribe() as queue:
                assert hub.subscriber_count == 1
                event_name, initial_payload = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert event_name == "pipeline_progress"
                assert initial_payload["counts"]["queued"] == 1
                assert initial_payload["counts"]["succeeded"] == 0
                lane_names = {lane["lane"] for lane in initial_payload["lanes"]}
                assert "audio_cpu" in lane_names
                assert len(lane_names) == 9
                assert initial_payload["system_health"] is not None

                # No DB change over multiple intervals -> zero duplicate broadcasts
                await asyncio.sleep(0.14)
                assert queue.empty()

                # 3. Simulate separate `mirrormere worker` process completing the job in SQLite WAL
                with db.write_tx() as conn:
                    claimed = jobs_q.claim_job(conn, lane="thumbs", worker_id="ext-worker-1")
                    assert claimed is not None and int(claimed["id"]) == job_id
                    assert jobs_q.complete_job(conn, job_id=job_id, worker_id="ext-worker-1") is True

                event_name2, updated_payload = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert event_name2 == "pipeline_progress"
                assert updated_payload["counts"]["queued"] == 0
                assert updated_payload["counts"]["succeeded"] == 1

            # 4. After last subscriber disconnects, broadcaster returns to zero work
            assert hub.subscriber_count == 0
            await asyncio.sleep(0.08)
            settled_polls = poll_calls
            await asyncio.sleep(0.16)
            assert poll_calls == settled_polls

        assert app.state.pipeline_watcher_task is not None
        assert app.state.pipeline_watcher_task.done()
    finally:
        db.close()
