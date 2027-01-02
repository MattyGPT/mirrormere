"""Tests for Remote Auth (Passkeys, Password+TOTP MFA, Device Tokens), Security Middleware, Read-Only Standby & Mobile Upload API."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pyotp
import pytest
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database


def _make_remote_app(tmp_path: Path, *, read_only: bool = False) -> tuple[TestClient, Database, Path]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    inbox_dir = tmp_path / "camera_uploads"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        conn.execute(
            "INSERT INTO libraries (name, root_path, role, is_inbox) VALUES ('Camera Uploads', ?, 'inbox', 1)",
            (str(inbox_dir.resolve()),),
        )

    app = create_app(
        config=cfg,
        db=db,
        extra_allowed_hosts=("mirrormere.app", "www.mirrormere.app"),
        allow_test_hosts=True,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        pipeline_sse_interval_sec=0,
        use_keyring=False,
        read_only_mode=read_only,
    )
    return TestClient(app), db, inbox_dir


def test_remote_host_blocks_unauthenticated_and_local_fs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = _make_remote_app(tmp_path)
    with client:
        # Localhost stays frictionless
        local_boot = client.get("/api/bootstrap", headers={"Host": "127.0.0.1:8742"})
        assert local_boot.status_code == 200
        assert local_boot.json()["is_remote"] is False

        # Unknown host is rejected with 403
        bad_host = client.get("/api/auth/status", headers={"Host": "evil.example.com"})
        assert bad_host.status_code == 403

        # Remote mirrormere.app: /api/auth/status & /api/healthz are public, /api/bootstrap requires auth
        status_resp = client.get("/api/auth/status", headers={"Host": "mirrormere.app"})
        assert status_resp.status_code == 200
        st = status_resp.json()
        assert st["is_remote"] is True
        assert st["setup_required"] is True
        assert st["authenticated"] is False

        health = client.get("/api/healthz", headers={"Host": "mirrormere.app"})
        assert health.status_code == 200

        unauth_boot = client.get("/api/bootstrap", headers={"Host": "mirrormere.app"})
        assert unauth_boot.status_code == 401

        # Remote setup without MIRRORMERE_SETUP_TOKEN is refused (403)
        csrf = st["csrf_token"]
        blocked_setup = client.post(
            "/api/auth/setup",
            headers={"Host": "mirrormere.app", "X-Mirrormere-CSRF": csrf},
            json={
                "username": "matt",
                "display_name": "Matt",
                "password": "correct-horse-battery-staple",
            },
        )
        assert blocked_setup.status_code == 403

        # Setup admin on remote host with valid bootstrap setup token
        monkeypatch.setenv("MIRRORMERE_SETUP_TOKEN", "bootstrap-secret-setup-token")
        setup = client.post(
            "/api/auth/setup",
            headers={
                "Host": "mirrormere.app",
                "X-Mirrormere-CSRF": csrf,
                "X-Mirrormere-Setup-Token": "bootstrap-secret-setup-token",
            },
            json={
                "username": "matt",
                "display_name": "Matt",
                "password": "correct-horse-battery-staple",
            },
        )
        assert setup.status_code == 200, setup.text

        # Now authenticated on mirrormere.app via session cookie
        authed_boot = client.get("/api/bootstrap", headers={"Host": "mirrormere.app"})
        assert authed_boot.status_code == 200
        assert authed_boot.json()["is_remote"] is True

        # Local filesystem directory browsing is ALWAYS blocked over public edge even when authenticated
        fs_resp = client.get("/api/fs/list", headers={"Host": "mirrormere.app"})
        assert fs_resp.status_code == 403
        fs_browse_public = client.get("/api/fs/browse", headers={"Host": "mirrormere.app"})
        assert fs_browse_public.status_code == 403


def test_tailscale_authenticated_fs_browse_allowed_but_edge_and_unauth_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_SETUP_TOKEN", "tailscale-setup-token")
    db = Database(tmp_path / "catalog.db")
    cfg = BootstrapConfig(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    app = create_app(
        config=cfg,
        db=db,
        extra_allowed_hosts=("mirrormere.app", "homelab.tailnet-example.ts.net"),
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
    )
    client = TestClient(app)
    with client:
        # Unauthenticated Tailscale request must return 401
        unauth = client.get("/api/fs/browse", headers={"Host": "homelab.tailnet-example.ts.net"})
        assert unauth.status_code == 401

        st = client.get("/api/auth/status", headers={"Host": "homelab.tailnet-example.ts.net"}).json()
        setup = client.post(
            "/api/auth/setup",
            headers={
                "Host": "homelab.tailnet-example.ts.net",
                "X-Mirrormere-CSRF": st["csrf_token"],
                "X-Mirrormere-Setup-Token": "tailscale-setup-token",
            },
            json={
                "username": "matt",
                "display_name": "Matt",
                "password": "correct-horse-battery-staple",
            },
        )
        assert setup.status_code == 200

        # Authenticated direct Tailscale browse succeeds (read-only)
        ok_resp = client.get(
            "/api/fs/browse",
            params={"path": str(tmp_path)},
            headers={"Host": "homelab.tailnet-example.ts.net"},
        )
        assert ok_resp.status_code == 200

        # Edge-proxied request claiming Tailscale host is still blocked (403)
        edge_resp = client.get(
            "/api/fs/browse",
            params={"path": str(tmp_path)},
            headers={
                "Host": "homelab.tailnet-example.ts.net",
                "X-Mirrormere-Edge": "1",
            },
        )
        assert edge_resp.status_code == 403

        # Mutating /api/fs/pick-directory stays blocked remotely (403)
        pick_resp = client.post(
            "/api/fs/pick-directory",
            headers={
                "Host": "homelab.tailnet-example.ts.net",
                "X-Mirrormere-CSRF": st["csrf_token"],
            },
            json={},
        )
        assert pick_resp.status_code == 403


def test_totp_mfa_recovery_codes_and_passkey_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_SETUP_TOKEN", "mfa-test-setup-token")
    client, _, _ = _make_remote_app(tmp_path)
    with client:
        st = client.get("/api/auth/status", headers={"Host": "mirrormere.app"}).json()
        csrf = st["csrf_token"]
        headers = {"Host": "mirrormere.app", "X-Mirrormere-CSRF": csrf}

        # Create initial admin
        res = client.post(
            "/api/auth/setup",
            headers={**headers, "X-Mirrormere-Setup-Token": "mfa-test-setup-token"},
            json={"username": "matt", "display_name": "Matt", "password": "super-secret-password-123"},
        )
        assert res.status_code == 200

        # Enroll TOTP MFA
        start = client.post("/api/auth/mfa/enroll/start", headers=headers)
        assert start.status_code == 200
        secret = start.json()["secret"]
        assert start.json()["qr_svg_data_uri"].startswith("data:image/svg+xml;base64,")

        code = pyotp.TOTP(secret).now()
        confirm = client.post("/api/auth/mfa/enroll/confirm", headers=headers, json={"code": code})
        assert confirm.status_code == 200
        recovery_codes = confirm.json()["recovery_codes"]
        assert len(recovery_codes) == 8

        # Passkey registration options work cleanly
        pk_opts = client.post("/api/auth/passkey/register/options", headers=headers)
        assert pk_opts.status_code == 200
        assert pk_opts.json()["options"]["rp"]["id"] == "mirrormere.app"

        # Logout
        assert client.post("/api/auth/logout", headers=headers).status_code == 200
        assert client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code == 401

        # Password login now requires second-factor MFA
        login = client.post(
            "/api/auth/login",
            headers=headers,
            json={"username": "matt", "password": "super-secret-password-123"},
        )
        assert login.status_code == 200
        assert login.json()["mfa_required"] is True
        assert login.json()["authenticated"] is False

        # Still blocked before completing MFA
        assert client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code == 401

        # Complete MFA using a single-use recovery code
        verify = client.post(
            "/api/auth/mfa/verify",
            headers=headers,
            json={"code": recovery_codes[0]},
        )
        assert verify.status_code == 200
        assert verify.json()["authenticated"] is True
        assert client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code == 200

        # Passkey discoverable login options are publicly reachable
        pk_login = client.post("/api/auth/passkey/login/options", headers=headers, json={})
        assert pk_login.status_code == 200
        assert pk_login.json()["options"]["rpId"] == "mirrormere.app"


def test_device_bearer_token_and_mobile_upload_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_SETUP_TOKEN", "mobile-test-setup-token")
    client, _, inbox_dir = _make_remote_app(tmp_path)
    with client:
        st = client.get("/api/auth/status", headers={"Host": "mirrormere.app"}).json()
        csrf = st["csrf_token"]
        headers = {"Host": "mirrormere.app", "X-Mirrormere-CSRF": csrf}

        assert (
            client.post(
                "/api/auth/setup",
                headers={**headers, "X-Mirrormere-Setup-Token": "mobile-test-setup-token"},
                json={"username": "matt", "display_name": "Matt", "password": "super-secret-password-123"},
            ).status_code
            == 200
        )

        # Create a revocable per-device Android Bearer token
        tok_resp = client.post(
            "/api/auth/tokens",
            headers=headers,
            json={"name": "OPPO Find X9 Ultra", "scopes": "full"},
        )
        assert tok_resp.status_code == 200
        raw_token = tok_resp.json()["token"]
        tok_id = tok_resp.json()["id"]
        assert raw_token.startswith("mmt_")

        # Logout browser session so only Bearer token authenticates
        client.post("/api/auth/logout", headers=headers)

        bearer_headers = {
            "Host": "mirrormere.app",
            "Authorization": f"Bearer {raw_token}",
        }

        # Capabilities handshake works via Bearer token (no cookie, no CSRF needed)
        caps = client.get("/api/mobile/capabilities", headers=bearer_headers)
        assert caps.status_code == 200
        assert caps.json()["upload_supported"] is True

        # Streaming upload into Camera Uploads Inbox
        payload = b"\xff\xd8\xff\xe0" + b"test-jpeg-payload-bytes" * 64
        sha = hashlib.sha256(payload).hexdigest()
        up = client.post(
            "/api/mobile/upload",
            headers={
                **bearer_headers,
                "X-Mirrormere-Filename": "IMG_20261226_120000.jpg",
                "X-Mirrormere-Sha256": sha,
                "X-Mirrormere-Captured-At": "2026-12-26T17:00:00Z",
            },
            content=payload,
        )
        assert up.status_code == 200, up.text
        assert up.json()["status"] == "uploaded"
        assert up.json()["sha256"] == sha
        assert (inbox_dir / "IMG_20261226_120000.jpg").is_file()

        # Check hashes endpoint
        chk = client.post(
            "/api/mobile/check-hashes",
            headers=bearer_headers,
            json={"sha256s": [sha]},
        )
        assert chk.status_code == 200
        assert chk.json()["missing"] == [sha]

        # Revoke token and verify immediate rejection
        revoke = client.delete(f"/api/auth/tokens/{tok_id}", headers=bearer_headers)
        assert revoke.status_code == 200
        after_revoke = client.get("/api/mobile/capabilities", headers=bearer_headers)
        assert after_revoke.status_code == 401


def test_read_only_standby_blocks_mutations_but_allows_browsing(tmp_path: Path) -> None:
    # First seed a user in writable mode, then mount read-only standby app over the same DB
    client_rw, db, _ = _make_remote_app(tmp_path, read_only=False)
    with client_rw:
        st = client_rw.get("/api/auth/status", headers={"Host": "127.0.0.1:8742"}).json()
        client_rw.post(
            "/api/auth/setup",
            headers={"Host": "127.0.0.1:8742", "X-Mirrormere-CSRF": st["csrf_token"]},
            json={"username": "matt", "display_name": "Matt", "password": "super-secret-password-123"},
        )
        tok = client_rw.post(
            "/api/auth/tokens",
            headers={"Host": "127.0.0.1:8742", "X-Mirrormere-CSRF": st["csrf_token"]},
            json={"name": "StandbyTest", "scopes": "full"},
        ).json()["token"]

    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    app_ro = create_app(
        config=cfg,
        db=db,
        extra_allowed_hosts=("mirrormere.app",),
        enable_theme_watcher=False,
        allow_hyprctl=False,
        pipeline_sse_interval_sec=0,
        use_keyring=False,
        read_only_mode=True,
    )
    with TestClient(app_ro) as client_ro:
        bearer = {"Host": "mirrormere.app", "Authorization": f"Bearer {tok}"}
        boot = client_ro.get("/api/bootstrap", headers=bearer)
        assert boot.status_code == 200
        assert boot.json()["read_only"] is True

        # Mutating endpoint returns 503 with read_only=True
        mut = client_ro.post(
            "/api/geo/ignore",
            headers=bearer,
            json={"asset_ids": [1]},
        )
        assert mut.status_code == 503
        assert mut.json()["read_only"] is True
