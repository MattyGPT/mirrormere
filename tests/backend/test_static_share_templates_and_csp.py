"""Tests for externalized Vite-built share/home/offline templates, /s/static/* route,
strict CSP without script-src 'unsafe-inline', mobile header wrap CSS, and static bundle exports."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.routes.sharing import public_share_static_asset
from mirrormere.config import BootstrapConfig, get_repo_root
from mirrormere.db.connection import Database
from mirrormere.worker.handlers import gallery_exporter
from mirrormere.worker.handlers.share_gallery_html import (
    SHARE_STATIC_ASSET_MIME_TYPES,
    get_share_static_dir,
    render_editorial_album_html,
    render_password_prompt_html,
)
from mirrormere.worker.handlers.share_renderer import publish_self_hosted_static_album


class _ScriptAndHandlerAuditor(HTMLParser):
    """Parse HTML and collect every <script>, <style>, <link>, and inline on*= handler."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[dict[str, Any]] = []
        self.styles_count = 0
        self.stylesheets: list[str] = []
        self.inline_event_handlers: list[tuple[str, str]] = []
        self._current_script: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        for k in attr_map:
            if k.startswith("on"):
                self.inline_event_handlers.append((tag, k))
        t = tag.lower()
        if t == "script":
            self._current_script = {"attrs": attr_map, "body": ""}
        elif t == "style":
            self.styles_count += 1
        elif t == "link" and attr_map.get("rel", "").lower() == "stylesheet":
            self.stylesheets.append(attr_map.get("href", ""))

    def handle_data(self, data: str) -> None:
        if self._current_script is not None:
            self._current_script["body"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._current_script is not None:
            self.scripts.append(self._current_script)
            self._current_script = None


def _audit_html_no_inline_js(html_text: str) -> _ScriptAndHandlerAuditor:
    auditor = _ScriptAndHandlerAuditor()
    auditor.feed(html_text)
    assert auditor.inline_event_handlers == [], (
        f"Found inline HTML event handler(s) violating script-src 'self': {auditor.inline_event_handlers}"
    )
    for sc in auditor.scripts:
        attrs = sc["attrs"]
        sc_type = attrs.get("type", "").strip().lower()
        has_src = bool(attrs.get("src", "").strip())
        if sc_type == "application/json":
            continue
        assert has_src and not sc["body"].strip(), (
            f"Found inline executable <script> violating script-src 'self': attrs={attrs}, body={sc['body'][:80]!r}"
        )
    return auditor


def _extract_csp_directive(csp_header: str, directive: str) -> str:
    for part in csp_header.split(";"):
        cleaned = part.strip()
        if cleaned.startswith(f"{directive} ") or cleaned == directive:
            return cleaned
    return ""


def _make_app_and_photo(tmp_path: Path, *, read_only_mode: bool = False) -> tuple[Any, BootstrapConfig, Database, int]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    lib_root = tmp_path / "photos"
    lib_root.mkdir(parents=True, exist_ok=True)
    img_path = lib_root / "alpine.jpg"
    Image.new("RGB", (1200, 800), color=(70, 120, 175)).save(img_path, format="JPEG", quality=90)

    with db.write_tx() as wconn:
        lib_id = int(
            wconn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('Main', ?) RETURNING id",
                (str(lib_root.resolve()),),
            ).fetchone()["id"]
        )
        asset_id = int(
            wconn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    user_caption, status
                )
                VALUES (?, 'alpine.jpg', '', 'alpine.jpg', 'alpine', 'jpg',
                        'photo', 'image/jpeg', 32768, 1, 1200, 800, 1.5,
                        '2026-09-14T15:00:00.000Z', 2026, 9, 14, 'Ridge at dusk', 'active')
                RETURNING id
                """,
                (lib_id,),
            ).fetchone()["id"]
        )

    fake_spa = tmp_path / "spa"
    fake_spa.mkdir(parents=True, exist_ok=True)
    (fake_spa / "index.html").write_text(
        '<!doctype html><html><head><title>Mirrormere</title></head>'
        '<body><div id="root"></div><script type="module" src="/assets/index.js"></script></body></html>',
        encoding="utf-8",
    )

    app = create_app(
        config=cfg,
        db=db,
        extra_allowed_hosts=("mirrormere.app",),
        allow_test_hosts=True,
        static_dir=fake_spa,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
        read_only_mode=read_only_mode,
    )
    return app, cfg, db, asset_id


def test_vite_built_share_bundles_exist_and_satisfy_invariants() -> None:
    static_dir = get_share_static_dir()
    assert static_dir.is_dir()

    for asset_name in SHARE_STATIC_ASSET_MIME_TYPES:
        path = static_dir / asset_name
        assert path.is_file(), f"Missing committed Vite bundle: {path}"
        content = path.read_text(encoding="utf-8")
        assert len(content) > 200
        if asset_name.endswith(".js"):
            assert content.startswith("(()=>{"), f"{asset_name} must be an isolated IIFE"
            assert content.rstrip().endswith("})();"), f"{asset_name} must terminate IIFE cleanly"

    # Offline gallery bundles must have zero external URLs and zero plaintext WebP markers
    off_js = (static_dir / "offline-gallery.js").read_text(encoding="utf-8")
    off_css = (static_dir / "offline-gallery.css").read_text(encoding="utf-8")
    for required in ("crypto.subtle", "PBKDF2", "AES-GCM", "IntersectionObserver", "createObjectURL", "ENCRYPTED_GALLERY_CONFIG"):
        assert required in off_js
    for forbidden in ("http://", "https://", "WEBP", "RIFF", "UklGR"):
        assert forbidden not in off_js
        assert forbidden not in off_css


def test_share_static_route_serves_allowlisted_assets_and_blocks_traversal(tmp_path: Path) -> None:
    app, _, db, _ = _make_app_and_photo(tmp_path)
    try:
        with TestClient(app) as client:
            for asset_name, expected_mime in SHARE_STATIC_ASSET_MIME_TYPES.items():
                # Accessible anonymously on both localhost and public remote host
                for host in ("127.0.0.1:8742", "mirrormere.app"):
                    resp = client.get(f"/s/static/{asset_name}", headers={"Host": host})
                    assert resp.status_code == 200, f"Failed fetching /s/static/{asset_name} on {host}"
                    assert resp.headers["content-type"].startswith(expected_mime.split(";")[0])
                    assert resp.headers["cache-control"] == "public, max-age=86400"
                    assert resp.headers["x-content-type-options"] == "nosniff"
                    assert len(resp.content) > 200

            # Path traversal, dotfiles, and non-allowlisted names strictly 404
            for bad_path in (
                "/s/static/..%2F..%2Fetc%2Fpasswd",
                "/s/static/..%5C..%5Cetc%5Cpasswd",
                "/s/static/.env",
                "/s/static/.auth.json",
                "/s/static/share_gallery_html.py",
                "/s/static/unknown.js",
                "/s/static/share-gallery.js.map",
                "/s/static/share-gallery.js/../../etc/passwd",
            ):
                bad = client.get(bad_path, headers={"Host": "mirrormere.app"})
                assert bad.status_code == 404, f"Expected 404 for {bad_path}, got {bad.status_code}"

            # Even if an HTTP client normalizes /s/static/../../etc/passwd -> /etc/passwd,
            # /etc/passwd is never disclosed and the handler itself strictly rejects traversal.
            norm_res = client.get("/s/static/../../etc/passwd", headers={"Host": "mirrormere.app"})
            assert "root:" not in norm_res.text
            for bad_name in ("../../etc/passwd", "../security.py", ".env", "share-gallery.js\x00"):
                with pytest.raises(HTTPException) as exc_info:
                    public_share_static_asset(bad_name)
                assert exc_info.value.status_code == 404
    finally:
        db.close()


def test_csp_drops_unsafe_inline_from_script_src_and_frontend_index_is_clean(tmp_path: Path) -> None:
    app, _, db, asset_id = _make_app_and_photo(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            link = client.post(
                "/api/share/links",
                headers={"X-Mirrormere-CSRF": csrf},
                json={"title": "CSP Check Album", "asset_ids": [asset_id]},
            ).json()
            pw_link = client.post(
                "/api/share/links",
                headers={"X-Mirrormere-CSRF": csrf},
                json={"title": "Locked CSP Album", "asset_ids": [asset_id], "password": "secret-password-1"},
            ).json()

            for path, headers in (
                ("/api/healthz", {"Host": "127.0.0.1:8742"}),
                ("/", {"Host": "127.0.0.1:8742"}),
                ("/about", {"Host": "mirrormere.app"}),
                ("/home", {"Host": "mirrormere.app"}),
                (f"/s/{link['token']}", {"Host": "mirrormere.app"}),
                (f"/s/{pw_link['token']}", {"Host": "mirrormere.app"}),
                ("/s/static/share-gallery.js", {"Host": "mirrormere.app"}),
            ):
                res = client.get(path, headers=headers)
                assert res.status_code == 200, f"Unexpected status for {path}: {res.status_code}"
                csp = res.headers.get("content-security-policy", "")
                assert "default-src 'self'" in csp
                assert "frame-ancestors 'none'" in csp
                script_src = _extract_csp_directive(csp, "script-src")
                assert script_src == "script-src 'self'", f"Unexpected script-src on {path}: {script_src!r}"
                assert "'unsafe-inline'" not in script_src

        # Confirm real frontend/index.html also has zero inline executable scripts or on*= handlers
        frontend_index = get_repo_root() / "frontend" / "index.html"
        assert frontend_index.is_file()
        _audit_html_no_inline_js(frontend_index.read_text(encoding="utf-8"))
    finally:
        db.close()


def test_share_gallery_and_public_home_html_shells_prevent_script_injection(tmp_path: Path) -> None:
    app, _, db, asset_id = _make_app_and_photo(tmp_path)
    try:
        hostile = '</script><script>alert("xss")</script><!--breakout'
        rendered = render_editorial_album_html(
            title=f"Trip {hostile}",
            description=f"Desc {hostile}",
            items=[
                {
                    "id": asset_id,
                    "src": "/s/tok/media/1",
                    "src_640": "/s/tok/media/1?tier=640",
                    "src_1280": "/s/tok/media/1?tier=1280",
                    "src_2560": "/s/tok/media/1?tier=2560",
                    "download_src": "/s/tok/media/1?download=1",
                    "filename": "alpine.jpg",
                    "caption": f"Cap {hostile}",
                    "date": "2026-09-14",
                    "width": 1200,
                    "height": 800,
                    "aspect_ratio": 1.5,
                }
            ],
            allow_download=True,
            allow_favorites=True,
            favorites_url="/s/tok/favorites",
            download_all_url="/s/tok/download.zip",
            pick_goal_count=25,
        )

        # Zero inline executable JS, zero inline on*= handlers, zero inline <style> blocks
        auditor = _audit_html_no_inline_js(rendered)
        assert auditor.styles_count == 0
        assert "/s/static/share-gallery.css" in auditor.stylesheets
        assert any(sc["attrs"].get("src") == "/s/static/share-gallery.js" for sc in auditor.scripts)
        assert 'id="pick-goal-pill"' in rendered
        assert "0 / 25 picks" in rendered

        # Verify JSON config block did NOT break out of <script> and parses cleanly
        json_scripts = [sc for sc in auditor.scripts if sc["attrs"].get("id") == "mm-share-config"]
        assert len(json_scripts) == 1
        assert "</script>" not in json_scripts[0]["body"]
        assert "<!--" not in json_scripts[0]["body"]
        parsed = json.loads(json_scripts[0]["body"])
        assert parsed["config"]["title"] == f"Trip {hostile}"
        assert parsed["config"]["pick_goal_count"] == 25
        assert parsed["items"][0]["caption"] == f"Cap {hostile}"

        # Password prompt has zero scripts and zero inline <style>
        prompt_html = render_password_prompt_html(
            title=f"Locked {hostile}",
            unlock_action="/s/tok/unlock",
            error_message="Wrong password",
        )
        prompt_audit = _audit_html_no_inline_js(prompt_html)
        assert prompt_audit.styles_count == 0
        assert prompt_audit.scripts == []
        assert "/s/static/share-gallery.css" in prompt_audit.stylesheets

        # Live /about homepage shell & live /s/{token} with pick_goal_count also pass zero-inline-JS audit
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            goal_link = client.post(
                "/api/share/links",
                headers={"X-Mirrormere-CSRF": csrf},
                json={
                    "title": "Proofing Album",
                    "asset_ids": [asset_id],
                    "allow_favorites": True,
                    "pick_goal_count": 12,
                },
            )
            assert goal_link.status_code == 200
            goal_data = goal_link.json()
            assert goal_data["pick_goal_count"] == 12

            goal_page = client.get(f"/s/{goal_data['token']}", headers={"Host": "mirrormere.app"})
            assert goal_page.status_code == 200
            goal_audit = _audit_html_no_inline_js(goal_page.text)
            assert goal_audit.styles_count == 0
            assert 'id="pick-goal-pill"' in goal_page.text
            assert "0 / 12 picks" in goal_page.text

            home_resp = client.get("/about", headers={"Host": "mirrormere.app"})
            assert home_resp.status_code == 200
            home_audit = _audit_html_no_inline_js(home_resp.text)
            assert home_audit.styles_count == 0
            assert "/s/static/public-home.css" in home_audit.stylesheets
            assert any(sc["attrs"].get("src") == "/s/static/public-home.js" for sc in home_audit.scripts)
            cfg_blocks = [sc for sc in home_audit.scripts if sc["attrs"].get("id") == "mm-home-config"]
            assert len(cfg_blocks) == 1
            home_cfg = json.loads(cfg_blocks[0]["body"])
            assert "github.com" in home_cfg["github_url"]
    finally:
        db.close()


def test_static_album_export_bundles_relative_static_assets_without_inline_js(tmp_path: Path) -> None:
    _app, cfg, db, asset_id = _make_app_and_photo(tmp_path)
    try:
        out_dir = tmp_path / "static_export"
        res = publish_self_hosted_static_album(
            db,
            cfg,
            title="Static Edge Album",
            asset_ids=[asset_id],
            output_dir=str(out_dir),
            strip_metadata=True,
            size_preset="compact",
        )
        assert res["published_count"] == 1
        assert (out_dir / "index.html").is_file()
        assert (out_dir / "static" / "share-gallery.css").is_file()
        assert (out_dir / "static" / "share-gallery.js").is_file()
        assert len(list((out_dir / "photos").glob("*.jpg"))) == 1

        html_text = (out_dir / "index.html").read_text(encoding="utf-8")
        auditor = _audit_html_no_inline_js(html_text)
        assert auditor.styles_count == 0
        assert "./static/share-gallery.css" in auditor.stylesheets
        assert any(sc["attrs"].get("src") == "./static/share-gallery.js" for sc in auditor.scripts)
    finally:
        db.close()


def test_mobile_share_gallery_header_wrap_css_rules() -> None:
    src_css = (get_repo_root() / "frontend" / "share-templates" / "share-gallery.css").read_text(
        encoding="utf-8"
    )
    built_css = (get_share_static_dir() / "share-gallery.css").read_text(encoding="utf-8")

    # Source CSS clearly handles narrow mobile phones (360px-430px) with wrap + truncation
    topbar_block = re.search(r"\.topbar\s*\{[^}]+\}", src_css)
    assert topbar_block is not None
    assert "flex-wrap: wrap" in topbar_block.group(0)
    assert "min-width: 0" in topbar_block.group(0)

    brand_block = re.search(r"\.topbar-brand\s*\{[^}]+\}", src_css)
    assert brand_block is not None
    assert "min-width: 0" in brand_block.group(0)

    title_block = re.search(r"\.topbar-title\s*\{[^}]+\}", src_css)
    assert title_block is not None
    assert "text-overflow: ellipsis" in title_block.group(0)

    assert "@media (max-width: 680px)" in src_css
    assert "@media (max-width: 430px)" in src_css

    # Built minified CSS preserves mobile breakpoints & wrap rules
    assert "flex-wrap:wrap" in built_css
    assert "max-width:430px" in built_css
    assert "max-width:680px" in built_css


def test_offline_gallery_html_uses_vite_bundles_and_escapes_json() -> None:
    hostile_manifest = {
        "title": "Offline </script><!--test",
        "subtitle": "Sub",
        "generated_at": "2026-09-14T00:00:00Z",
        "items": [],
    }
    plain_html = gallery_exporter._render_unencrypted_html(hostile_manifest)
    assert 'id="mm-offline-manifest"' in plain_html
    assert "</script><!--test" not in plain_html
    assert "http://" not in plain_html
    assert "https://" not in plain_html

    enc_html = gallery_exporter._render_encrypted_html("manifest.enc")
    assert 'id="mm-offline-config"' in enc_html
    assert "crypto.subtle" in enc_html
    assert "IntersectionObserver" in enc_html
    assert "createObjectURL" in enc_html
    assert "WEBP" not in enc_html
    assert "http://" not in enc_html
    assert "https://" not in enc_html
