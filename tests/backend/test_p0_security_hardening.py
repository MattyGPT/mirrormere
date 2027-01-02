"""Comprehensive Phase 0 security, auth, settings, SSRF, media, and headless secrets hardening tests."""

from __future__ import annotations

import inspect
import os
import stat
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from keyring.errors import KeyringLocked
from PIL import Image

from mirrormere import auth as auth_core
from mirrormere.api.app import create_app
from mirrormere.api.routes.media import (
    PROXY_CACHE_CONTROL,
    PROXY_VERSIONED_CACHE_CONTROL,
    get_media_original,
)
from mirrormere.api.security import (
    CSRF_HEADER,
    LocalhostSecurityMiddleware,
    _extract_client_ip,
)
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import settings as settings_q
from mirrormere.secrets import (
    GEMINI_API_KEY_NAME,
    TAILSCALE_AUTH_TOKEN_NAME,
    TOTP_ENCRYPTION_KEY_NAME,
    get_secret,
    set_secret,
)


def _make_stack(
    tmp_path: Path,
    *,
    extra_allowed_hosts: tuple[str, ...] = ("mirrormere.app", "homelab.tailnet.ts.net"),
    allow_test_hosts: bool = False,
    read_only_mode: bool = False,
    db: Database | None = None,
    cloud_transport: Any | None = None,
    csrf_token: str | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    database = db if db is not None else Database(cfg.catalog_db_path)
    if not read_only_mode:
        database.migrate(backups_dir=cfg.backups_dir)
        with database.write_tx() as conn:
            auth_core.ensure_auth_tables(conn)

    app = create_app(
        config=cfg,
        db=database,
        csrf_token=csrf_token,
        extra_allowed_hosts=extra_allowed_hosts,
        allow_test_hosts=allow_test_hosts,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
        read_only_mode=read_only_mode,
        cloud_transport=cloud_transport,
    )
    return app, cfg, database


def _seed_photo_asset(db: Database, lib_dir: Path, filename: str = "sample.jpg") -> tuple[int, Path]:
    lib_dir.mkdir(parents=True, exist_ok=True)
    img_path = lib_dir / filename
    Image.new("RGB", (640, 480), color=(40, 120, 200)).save(img_path, format="JPEG", quality=90)
    st = img_path.stat()
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('TestLib', ?) RETURNING id",
                (str(lib_dir.resolve()),),
            ).fetchone()["id"]
        )
        asset_id = int(
            conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    status
                )
                VALUES (?, ?, '', ?, ?, '.jpg', 'photo', 'image/jpeg', ?, ?,
                        640, 480, 1.3333, '2026-06-15T12:00:00Z', 2026, 6, 15, 'active')
                RETURNING id
                """,
                (lib_id, filename, filename, Path(filename).stem, st.st_size, st.st_mtime_ns),
            ).fetchone()["id"]
        )
    return asset_id, img_path


# ============================================================================
# 1. Remote Auth Bypass, TCP Peer Loopback, IPv6 Host, Setup Guard, Proxy IP & LRU
# ============================================================================


def test_allow_test_hosts_defaults_to_false() -> None:
    assert inspect.signature(create_app).parameters["allow_test_hosts"].default is False
    assert (
        inspect.signature(LocalhostSecurityMiddleware.__init__).parameters["allow_test_hosts"].default
        is False
    )


@pytest.mark.asyncio
async def test_remote_tcp_peer_cannot_bypass_auth_with_spoofed_loopback_or_testserver_host(
    tmp_path: Path,
) -> None:
    app, _, db = _make_stack(tmp_path)
    try:
        # 1. Non-loopback LAN peer spoofing Host: 127.0.0.1 / localhost / [::1] MUST be remote (401)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.168.1.50", 44444)),
            base_url="http://127.0.0.1:8742",
        ) as lan_client:
            for spoof_host in ("127.0.0.1:8742", "localhost:8742", "[::1]:8742"):
                boot = await lan_client.get("/api/bootstrap", headers={"Host": spoof_host})
                assert boot.status_code == 401, f"Expected 401 for LAN peer spoofing {spoof_host}"
                st = await lan_client.get("/api/auth/status", headers={"Host": spoof_host})
                assert st.status_code == 200
                assert st.json()["is_remote"] is True

            # Non-loopback peer spoofing Host: testserver MUST be rejected at Host gate (403)
            spoof_testserver = await lan_client.get(
                "/api/auth/status", headers={"Host": "testserver"}
            )
            assert spoof_testserver.status_code == 403

        # 2. Real loopback IPv4 peer with Host: testserver is rejected when allow_test_hosts=False
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 51234)),
            base_url="http://127.0.0.1:8742",
        ) as local_v4:
            ts_resp = await local_v4.get("/api/healthz", headers={"Host": "testserver"})
            assert ts_resp.status_code == 403

            ok_boot = await local_v4.get("/api/bootstrap", headers={"Host": "127.0.0.1:8742"})
            assert ok_boot.status_code == 200
            assert ok_boot.json()["is_remote"] is False

            # Loopback proxy forwarding CF-Connecting-IP MUST still be classified as remote (401)
            cf_boot = await local_v4.get(
                "/api/bootstrap",
                headers={"Host": "127.0.0.1:8742", "CF-Connecting-IP": "203.0.113.10"},
            )
            assert cf_boot.status_code == 401

        # 3. Real loopback IPv6 peer with bracketed Host: [::1]:8742 works cleanly (fixes split(":", 1) bug)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("::1", 51235)),
            base_url="http://[::1]:8742",
        ) as local_v6:
            v6_boot = await local_v6.get("/api/bootstrap", headers={"Host": "[::1]:8742"})
            assert v6_boot.status_code == 200
            assert v6_boot.json()["is_remote"] is False

            v6_status = await local_v6.get("/api/auth/status", headers={"Host": "[::1]:8742"})
            assert v6_status.status_code == 200
            assert v6_status.json()["is_remote"] is False

            # Passkey login options must compute rpId='localhost' for [::1]:8742 without failing
            csrf = v6_status.json()["csrf_token"]
            pk_opts = await local_v6.post(
                "/api/auth/passkey/login/options",
                headers={"Host": "[::1]:8742", CSRF_HEADER: csrf},
                json={},
            )
            assert pk_opts.status_code == 200
            assert pk_opts.json()["options"]["rpId"] == "localhost"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_setup_guard_refuses_remote_without_valid_setup_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, db = _make_stack(tmp_path)
    try:
        # 1. LAN peer spoofing Host: 127.0.0.1:8742 cannot call /api/auth/setup (403)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.168.1.99", 45000)),
            base_url="http://127.0.0.1:8742",
        ) as lan_client:
            csrf = (
                await lan_client.get("/api/auth/status", headers={"Host": "127.0.0.1:8742"})
            ).json()["csrf_token"]
            res = await lan_client.post(
                "/api/auth/setup",
                headers={"Host": "127.0.0.1:8742", CSRF_HEADER: csrf},
                json={"username": "evil", "display_name": "Evil", "password": "long-password-123"},
            )
            assert res.status_code == 403

        # 2. Remote host mirrormere.app without MIRRORMERE_SETUP_TOKEN -> 403
        monkeypatch.delenv("MIRRORMERE_SETUP_TOKEN", raising=False)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 45001)),
            base_url="http://mirrormere.app",
        ) as remote_client:
            csrf = (
                await remote_client.get("/api/auth/status", headers={"Host": "mirrormere.app"})
            ).json()["csrf_token"]
            no_tok = await remote_client.post(
                "/api/auth/setup",
                headers={"Host": "mirrormere.app", CSRF_HEADER: csrf},
                json={"username": "matt", "display_name": "Matt", "password": "long-password-123"},
            )
            assert no_tok.status_code == 403

            # Wrong setup token -> 403
            monkeypatch.setenv("MIRRORMERE_SETUP_TOKEN", "expected-bootstrap-secret")
            wrong_tok = await remote_client.post(
                "/api/auth/setup",
                headers={
                    "Host": "mirrormere.app",
                    CSRF_HEADER: csrf,
                    "X-Mirrormere-Setup-Token": "wrong-token",
                },
                json={"username": "matt", "display_name": "Matt", "password": "long-password-123"},
            )
            assert wrong_tok.status_code == 403

            # Valid setup token -> 200
            good_tok = await remote_client.post(
                "/api/auth/setup",
                headers={
                    "Host": "mirrormere.app",
                    CSRF_HEADER: csrf,
                    "X-Mirrormere-Setup-Token": "expected-bootstrap-secret",
                },
                json={"username": "matt", "display_name": "Matt", "password": "long-password-123"},
            )
            assert good_tok.status_code == 200
            assert good_tok.json()["authenticated"] is True
    finally:
        db.close()


def test_trusted_proxy_ip_extraction_and_rate_limiter_bounded_lru(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {
        b"cf-connecting-ip": b"198.51.100.7",
        b"x-forwarded-for": b"1.1.1.1, 198.51.100.42",
    }

    # Untrusted external peer -> MUST ignore CF-Connecting-IP and X-Forwarded-For
    untrusted_scope: dict[str, Any] = {"type": "http", "client": ("203.0.113.99", 55555)}
    assert _extract_client_ip(headers, untrusted_scope) == "203.0.113.99"

    # Untrusted LAN peer (not in default trusted list) -> ignored
    lan_scope: dict[str, Any] = {"type": "http", "client": ("192.168.1.50", 55555)}
    assert _extract_client_ip(headers, lan_scope) == "192.168.1.50"

    # Loopback peer trusts CF-Connecting-IP
    loop_scope: dict[str, Any] = {"type": "http", "client": ("127.0.0.1", 55555)}
    assert _extract_client_ip(headers, loop_scope) == "198.51.100.7"

    # Docker bridge peer trusts X-Forwarded-For right-most untrusted hop (ignores spoofed 1.1.1.1)
    docker_scope: dict[str, Any] = {"type": "http", "client": ("172.17.0.2", 55555)}
    assert (
        _extract_client_ip({b"x-forwarded-for": b"1.1.1.1, 198.51.100.42"}, docker_scope)
        == "198.51.100.42"
    )

    # Custom MIRRORMERE_TRUSTED_PROXIES CIDR
    monkeypatch.setenv("MIRRORMERE_TRUSTED_PROXIES", "10.99.0.0/24")
    custom_scope: dict[str, Any] = {"type": "http", "client": ("10.99.0.5", 55555)}
    assert (
        _extract_client_ip({b"x-forwarded-for": b"198.51.100.88"}, custom_scope) == "198.51.100.88"
    )

    # AuthRateLimiter strictly bounds _buckets under IP floods (LRU/TTL eviction)
    limiter = auth_core.AuthRateLimiter(max_attempts=3, window_sec=60.0, max_buckets=32)
    for i in range(400):
        allowed, _ = limiter.check_and_record(f"login:203.0.113.{i}")
        assert allowed is True
    assert len(limiter._buckets) <= 32

    # Recent IP remains tracked and hits limit at attempt #4
    for _ in range(3):
        ok, _ = limiter.check_and_record("login:hot-attacker")
        assert ok is True
    blocked, retry = limiter.check_and_record("login:hot-attacker")
    assert blocked is False
    assert retry >= 1


# ============================================================================
# 2. Token Scopes, User Roles, Principal Attachment & Stateless Standby
# ============================================================================


def test_bearer_token_read_scope_and_member_role_enforcement(tmp_path: Path) -> None:
    app, _, db = _make_stack(tmp_path)
    asset_id, img_path = _seed_photo_asset(db, tmp_path / "photos")

    admin = auth_core.create_user(
        db, username="matt", display_name="Matt", password="admin-password-1234", role="admin"
    )
    member = auth_core.create_user(
        db, username="emily", display_name="Emily", password="member-password-1234", role="member"
    )
    admin_read_tok = auth_core.create_api_token(
        db, user_id=admin["id"], name="ReadOnlyCLI", scopes="read"
    )["token"]
    member_full_tok = auth_core.create_api_token(
        db, user_id=member["id"], name="MemberPhone", scopes="full"
    )["token"]
    admin_full_tok = auth_core.create_api_token(
        db, user_id=admin["id"], name="AdminPhone", scopes="full"
    )["token"]

    try:
        with TestClient(app) as client:
            read_h = {"Host": "mirrormere.app", "Authorization": f"Bearer {admin_read_tok}"}
            member_h = {"Host": "mirrormere.app", "Authorization": f"Bearer {member_full_tok}"}
            member_ts_h = {
                "Host": "homelab.tailnet.ts.net",
                "Authorization": f"Bearer {member_full_tok}",
            }
            admin_h = {"Host": "mirrormere.app", "Authorization": f"Bearer {admin_full_tok}"}

            # --- A. Read-scoped bearer token ---
            assert client.get("/api/bootstrap", headers=read_h).status_code == 200
            assert client.get("/api/assets", headers=read_h).status_code == 200

            # Read-only query POSTs remain allowed for read-scoped bearer tokens
            assert (
                client.post("/api/search", headers=read_h, json={"query": ""}).status_code != 403
            )
            assert (
                client.post(
                    "/api/geo/recommendations",
                    headers=read_h,
                    json={"asset_ids": [asset_id]},
                ).status_code
                != 403
            )
            assert (
                client.post(
                    "/api/geo/date-suggestions",
                    headers=read_h,
                    json={"asset_ids": [asset_id]},
                ).status_code
                != 403
            )

            # Mutating methods rejected with 403 for read-scoped token
            assert (
                client.patch(
                    "/api/settings", headers=read_h, json={"updates": {"offline_mode": "true"}}
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/collections",
                    headers=read_h,
                    json={"name": "Blocked", "kind": "manual"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/assets/{asset_id}/delete",
                    headers=read_h,
                    json={"confirm": True, "mode": "trash"},
                ).status_code
                == 403
            )

            # --- B. Member role blocked on ALL admin-only routes ---
            assert client.get("/api/bootstrap", headers=member_h).status_code == 200
            assert client.get("/api/settings", headers=member_h).status_code == 403
            assert (
                client.patch(
                    "/api/settings", headers=member_h, json={"updates": {"offline_mode": "true"}}
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/settings/import",
                    headers=member_h,
                    json={"settings": {"proxy_cache_max_gib": "20"}},
                ).status_code
                == 403
            )
            assert client.get("/api/libraries", headers=member_h).status_code == 403
            assert (
                client.post(
                    "/api/libraries",
                    headers=member_h,
                    json={"name": "Nope", "root_path": str(tmp_path)},
                ).status_code
                == 403
            )
            # Member blocked on /api/fs/browse even over direct Tailscale!
            assert (
                client.get(
                    "/api/fs/browse", params={"path": str(tmp_path)}, headers=member_ts_h
                ).status_code
                == 403
            )
            assert client.post("/api/ops/verify", headers=member_h).status_code == 403
            assert client.post("/api/ops/backup", headers=member_h).status_code == 403
            assert (
                client.post(
                    "/api/cloud/approve",
                    headers=member_h,
                    json={"operation_type": "cloud_edit_propose", "asset_ids": [asset_id]},
                ).status_code
                == 403
            )
            assert client.post("/api/cloud/models/refresh", headers=member_h).status_code == 403
            assert client.get("/api/auth/users", headers=member_h).status_code == 403

            # Member blocked on permanent asset deletion (mode == "permanent") -> 403, file untouched
            perm_del = client.post(
                f"/api/assets/{asset_id}/delete",
                headers=member_h,
                json={"confirm": True, "mode": "permanent"},
            )
            assert perm_del.status_code == 403
            assert img_path.is_file()

            # Member allowed on non-permanent delete check (reaches handler with replayed body)
            trash_no_confirm = client.post(
                f"/api/assets/{asset_id}/delete",
                headers=member_h,
                json={"confirm": False, "mode": "trash"},
            )
            assert trash_no_confirm.status_code == 400  # Handler received full body!

            # Admin succeeds on admin routes
            assert client.get("/api/settings", headers=admin_h).status_code == 200
            assert client.get("/api/auth/users", headers=admin_h).status_code == 200

            # Local loopback auto-admin continues to resolve as role='admin'
            assert client.get("/api/settings", headers={"Host": "127.0.0.1:8742"}).status_code == 200
    finally:
        db.close()


def test_stateless_standby_session_cookies_and_failover_csrf_zero_db_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("MIRRORMERE_TOTP_KEY", shared_key)
    monkeypatch.setenv("MIRRORMERE_DISABLE_KEYRING", "1")

    home_app, _, db = _make_stack(tmp_path, read_only_mode=False)
    user = auth_core.create_user(
        db, username="matt", display_name="Matt", password="failover-password-123", role="admin"
    )
    enroll = auth_core.start_totp_enrollment(db, user["id"])
    totp = pyotp.TOTP(enroll["secret"])
    auth_core.confirm_totp_enrollment(db, user["id"], totp.now())

    standby_app, _, _ = _make_stack(tmp_path, read_only_mode=True, db=db)

    try:
        # 1. Deterministic HMAC-derived CSRF token matches identically across Home <-> Standby
        assert home_app.state.csrf_token == standby_app.state.csrf_token
        shared_csrf = home_app.state.csrf_token

        # 2. Prove OCI Standby performs ZERO SQLite writes during full Password + TOTP login & browsing
        def _forbid_db_write() -> Any:
            raise AssertionError("Read-only OCI Standby must NEVER call db.write_tx()!")

        with TestClient(standby_app) as standby_client:
            monkeypatch.setattr(db, "write_tx", _forbid_db_write)

            headers = {"Host": "mirrormere.app", CSRF_HEADER: shared_csrf}
            login = standby_client.post(
                "/api/auth/login",
                headers=headers,
                json={"username": "matt", "password": "failover-password-123"},
            )
            assert login.status_code == 200, login.text
            assert login.json()["mfa_required"] is True
            mfa_cookie = standby_client.cookies.get(auth_core.MFA_COOKIE_NAME)
            assert mfa_cookie and mfa_cookie.startswith(auth_core.STATELESS_SESSION_PREFIX)

            # Still blocked before completing MFA
            assert (
                standby_client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code
                == 401
            )

            # Complete TOTP MFA with zero DB writes -> issues mms1.* session cookie
            verify = standby_client.post(
                "/api/auth/mfa/verify",
                headers=headers,
                json={"code": totp.now()},
            )
            assert verify.status_code == 200, verify.text
            assert verify.json()["authenticated"] is True
            sess_cookie = standby_client.cookies.get(auth_core.SESSION_COOKIE_NAME)
            assert sess_cookie and sess_cookie.startswith(auth_core.STATELESS_SESSION_PREFIX)

            # Authenticated GET & read-only POST search work on Standby with shared CSRF
            boot = standby_client.get("/api/bootstrap", headers={"Host": "mirrormere.app"})
            assert boot.status_code == 200
            assert boot.json()["read_only"] is True
            assert boot.json()["csrf_token"] == shared_csrf

            srch = standby_client.post("/api/search", headers=headers, json={"query": ""})
            assert srch.status_code != 401 and srch.status_code != 403

            # Tampered stateless cookie is rejected (401)
            bad_cookie = sess_cookie[:-2] + ("AA" if not sess_cookie.endswith("AA") else "BB")
            standby_client.cookies.clear()
            standby_client.cookies.set(auth_core.SESSION_COOKIE_NAME, bad_cookie)
            assert (
                standby_client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code
                == 401
            )

        # 3. Failover back to Home PC: Standby's stateless cookie + CSRF work seamlessly on Home!
        monkeypatch.undo()
        monkeypatch.setenv("MIRRORMERE_TOTP_KEY", shared_key)
        monkeypatch.setenv("MIRRORMERE_DISABLE_KEYRING", "1")
        with TestClient(home_app) as home_client:
            home_client.cookies.set(auth_core.SESSION_COOKIE_NAME, sess_cookie)
            home_boot = home_client.get("/api/bootstrap", headers={"Host": "mirrormere.app"})
            assert home_boot.status_code == 200
            assert home_boot.json()["read_only"] is False
            assert home_boot.json()["csrf_token"] == shared_csrf

            # Stateful session cookie created on Home PC still works seamlessly
            raw_stateful, _ = auth_core.create_session(db, user_id=user["id"], mfa_verified=True)
            home_client.cookies.set(auth_core.SESSION_COOKIE_NAME, raw_stateful)
            assert (
                home_client.get("/api/bootstrap", headers={"Host": "mirrormere.app"}).status_code
                == 200
            )
    finally:
        db.close()


# ============================================================================
# 3. Settings Allowlist & Keyring Secret SSRF Elimination
# ============================================================================


def test_settings_allowlist_forbids_oci_share_secrets_and_internal_keys(tmp_path: Path) -> None:
    app, _, db = _make_stack(tmp_path, csrf_token="csrf-settings-allowlist")
    headers = {CSRF_HEADER: "csrf-settings-allowlist"}
    try:
        with TestClient(app) as client:
            for forbidden_key in (
                "oci_share_host",
                "oci_share_dir",
                "oci_share_ssh_key",
                "share_public_origin",
                "settings_version",
                "gemini_api_key",
                "arbitrary_evil_key",
            ):
                res = client.patch(
                    "/api/settings",
                    headers=headers,
                    json={"updates": {forbidden_key: "malicious-value"}},
                )
                assert res.status_code == 400, f"Expected 400 for forbidden key {forbidden_key}"

            # POST /api/settings/import strips all forbidden/unknown keys and imports only safe allowlisted keys
            imp = client.post(
                "/api/settings/import",
                headers=headers,
                json={
                    "settings": {
                        "proxy_cache_max_gib": "42",
                        "oci_share_host": "attacker@evil.example",
                        "oci_share_dir": "/tmp/pwn",
                        "oci_share_ssh_key": "/root/.ssh/id_ed25519",
                        "unknown_setting": "nope",
                    }
                },
            )
            assert imp.status_code == 200
            assert imp.json()["imported_count"] == 1
            with db.read_conn() as conn:
                assert settings_q.get_setting(conn, "proxy_cache_max_gib") == "42"
                assert settings_q.get_setting(conn, "oci_share_host") is None
                assert settings_q.get_setting(conn, "oci_share_dir") is None
                assert settings_q.get_setting(conn, "oci_share_ssh_key") is None
                assert settings_q.get_setting(conn, "unknown_setting") is None
    finally:
        db.close()


def test_cloud_routes_prevent_keyring_exfiltration_and_block_ssrf_targets(tmp_path: Path) -> None:
    outbound_calls: list[tuple[str, str]] = []

    class _SpyTransport:
        def list_models(self) -> list[dict[str, Any]]:
            return [{"id": "gpt-4.1-mini", "supports_vision": True}]

        def test_key(self) -> tuple[bool, str]:
            return True, "ok"

    app, _, db = _make_stack(
        tmp_path,
        csrf_token="csrf-ssrf",
        cloud_transport=_SpyTransport(),
    )
    admin = auth_core.create_user(
        db, username="matt", display_name="Matt", password="admin-password-1234", role="admin"
    )
    admin_tok = auth_core.create_api_token(
        db, user_id=admin["id"], name="AdminCLI", scopes="full"
    )["token"]

    local_h = {CSRF_HEADER: "csrf-ssrf"}
    remote_h = {"Host": "mirrormere.app", "Authorization": f"Bearer {admin_tok}"}

    try:
        with (
            patch(
                "mirrormere.worker.handlers.cloud_gemini.test_cloud_api_key",
                side_effect=lambda provider, key, *, base_url, transport=None: (
                    outbound_calls.append((key, base_url)) or (True, "ok")
                ),
            ),
            patch(
                "mirrormere.worker.handlers.cloud_gemini.list_cloud_models",
                side_effect=lambda provider, key, *, base_url, transport=None: (
                    outbound_calls.append((key, base_url))
                    or [{"id": "gpt-4.1-mini", "supports_vision": True}]
                ),
            ),
            TestClient(app) as client,
        ):
            # Store API key in keyring/secret store while saved base_url stays https://api.openai.com/v1
            client.put(
                "/api/settings/secrets/openai-compat-api-key",
                headers=local_h,
                json={"api_key": "sk-stored-keyring-secret"},
            )

            # 1. Attacker-supplied unsaved base_url WITHOUT raw api_key -> MUST be rejected (400), 0 outbound calls!
            r_exfil_test = client.post(
                "/api/settings/secrets/openai-compat-api-key/test",
                headers=local_h,
                json={"base_url": "https://attacker.evil/v1"},
            )
            assert r_exfil_test.status_code == 400
            assert "CLOUD_BASE_URL_MISMATCH" in r_exfil_test.text

            r_exfil_refresh = client.post(
                "/api/cloud/models/refresh",
                headers=local_h,
                json={"provider": "openai_compat", "base_url": "https://attacker.evil/v1"},
            )
            assert r_exfil_refresh.status_code == 400
            assert "CLOUD_BASE_URL_MISMATCH" in r_exfil_refresh.text
            assert outbound_calls == []

            # 2. Caller supplies explicit raw api_key -> allowed to probe new URL using ONLY caller's key
            r_inline = client.post(
                "/api/settings/secrets/openai-compat-api-key/test",
                headers=local_h,
                json={"base_url": "https://openrouter.ai/api/v1", "api_key": "sk-caller-only"},
            )
            assert r_inline.status_code == 200
            assert outbound_calls == [("sk-caller-only", "https://openrouter.ai/api/v1")]
            outbound_calls.clear()

            # 3. Matching saved base_url (even with trailing slash / default port) -> allowed with stored key
            r_saved = client.post(
                "/api/cloud/models/refresh",
                headers=local_h,
                json={"provider": "openai_compat", "base_url": "https://api.openai.com:443/v1/"},
            )
            assert r_saved.status_code == 200
            assert outbound_calls == [("sk-stored-keyring-secret", "https://api.openai.com:443/v1")]
            outbound_calls.clear()

            # 4. SSRF targets blocked unconditionally (metadata IP, hex IP, IPv6 link-local, non-http schemes)
            for ssrf_url in (
                "http://169.254.169.254/latest/meta-data",
                "http://0xa9fea9fe/latest/meta-data",
                "http://2852039166/latest/meta-data",
                "http://[fe80::1]/v1",
                "http://metadata.google.internal/computeMetadata/v1",
                "file:///etc/passwd",
                "gopher://127.0.0.1:6379/",
            ):
                r_ssrf = client.post(
                    "/api/settings/secrets/openai-compat-api-key/test",
                    headers=local_h,
                    json={"base_url": ssrf_url, "api_key": "sk-inline"},
                )
                assert r_ssrf.status_code == 400, f"Expected SSRF block for {ssrf_url}"
                r_ssrf_m = client.post(
                    "/api/cloud/models/refresh",
                    headers=local_h,
                    json={"provider": "openai_compat", "base_url": ssrf_url, "api_key": "sk-inline"},
                )
                assert r_ssrf_m.status_code == 400, f"Expected SSRF block for {ssrf_url}"

            # 5. Remote probing also blocks loopback & RFC1918 private addresses
            for remote_private_url in (
                "http://127.0.0.1:11434/v1",
                "http://localhost:8000/v1",
                "http://192.168.1.50:8000/v1",
                "http://10.0.0.5:8000/v1",
            ):
                r_priv = client.post(
                    "/api/settings/secrets/openai-compat-api-key/test",
                    headers=remote_h,
                    json={"base_url": remote_private_url, "api_key": "sk-inline"},
                )
                assert r_priv.status_code == 400, f"Expected remote SSRF block for {remote_private_url}"
            assert outbound_calls == []
    finally:
        db.close()


# ============================================================================
# 4. Media Cache-Control Leak Fix, HEAD, ETag, Last-Modified, If-Range & FD Safety
# ============================================================================


def test_media_cache_control_private_and_original_head_etag_if_range_no_fd_leak(
    tmp_path: Path,
) -> None:
    app, cfg, db = _make_stack(tmp_path)
    asset_id, img_path = _seed_photo_asset(db, tmp_path / "photos", "original_range.jpg")
    orig_bytes = img_path.read_bytes()

    # Seed cached proxy & face crop
    proxy_rel = f"micro_320/{asset_id % 256:02x}/{asset_id}.webp"
    proxy_abs = cfg.proxies_dir / proxy_rel
    proxy_abs.parent.mkdir(parents=True, exist_ok=True)
    proxy_abs.write_bytes(b"RIFF\x12\x00\x00\x00WEBPVP8 ")
    with db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO asset_proxies (
                asset_id, tier, rel_path, format, width, height, byte_size, source_mtime_ns
            )
            VALUES (?, 'micro_320', ?, 'webp', 320, 240, 16, 1700000000000000000)
            """,
            (asset_id, proxy_rel),
        )

    assert "public" not in PROXY_CACHE_CONTROL
    assert PROXY_CACHE_CONTROL == "private, max-age=86400"
    assert PROXY_VERSIONED_CACHE_CONTROL == "private, max-age=31536000, immutable"

    try:
        with TestClient(app) as client:
            # 1. Proxy Cache-Control is strictly private (immutable ONLY with ?v=)
            p_unver = client.get(f"/media/proxy/{asset_id}/micro_320")
            assert p_unver.status_code == 200
            assert p_unver.headers["cache-control"] == "private, max-age=86400"
            assert "public" not in p_unver.headers["cache-control"]

            p_ver = client.get(f"/media/proxy/{asset_id}/micro_320?v=99")
            assert p_ver.status_code == 200
            assert p_ver.headers["cache-control"] == "private, max-age=31536000, immutable"
            assert "public" not in p_ver.headers["cache-control"]

            # 2. HEAD /media/original/{asset_id} returns headers & empty body
            head_resp = client.head(f"/media/original/{asset_id}")
            assert head_resp.status_code == 200
            assert head_resp.content == b""
            assert head_resp.headers["content-length"] == str(len(orig_bytes))
            assert head_resp.headers["accept-ranges"] == "bytes"
            etag = head_resp.headers.get("etag", "")
            last_mod = head_resp.headers.get("last-modified", "")
            assert etag.startswith('"') and etag.endswith('"')
            assert last_mod.endswith("GMT")

            # HEAD with Range returns 206 with exact partial Content-Length and empty body
            head_partial = client.head(
                f"/media/original/{asset_id}", headers={"Range": "bytes=0-99"}
            )
            assert head_partial.status_code == 206
            assert head_partial.content == b""
            assert head_partial.headers["content-length"] == "100"
            assert head_partial.headers["content-range"] == f"bytes 0-99/{len(orig_bytes)}"

            # 3. If-None-Match returns 304 Not Modified
            not_mod = client.get(f"/media/original/{asset_id}", headers={"If-None-Match": etag})
            assert not_mod.status_code == 304
            assert not_mod.content == b""

            # 4. If-Range with matching strong ETag -> 206 Partial Content
            r_match = client.get(
                f"/media/original/{asset_id}",
                headers={"Range": "bytes=10-109", "If-Range": etag},
            )
            assert r_match.status_code == 206
            assert r_match.content == orig_bytes[10:110]

            # 5. If-Range with stale ETag -> 200 OK full representation (RFC 9110 §13.1.5)
            r_stale = client.get(
                f"/media/original/{asset_id}",
                headers={"Range": "bytes=10-109", "If-Range": '"stale-etag-mismatch"'},
            )
            assert r_stale.status_code == 200
            assert r_stale.content == orig_bytes

            # 6. If-Range with weak ETag -> 200 OK full representation (weak tags forbidden in If-Range)
            r_weak = client.get(
                f"/media/original/{asset_id}",
                headers={"Range": "bytes=10-109", "If-Range": f"W/{etag}"},
            )
            assert r_weak.status_code == 200
            assert r_weak.content == orig_bytes

            # 7. If-Range with matching Last-Modified -> 206; stale HTTP-date -> 200 full body
            r_date_ok = client.get(
                f"/media/original/{asset_id}",
                headers={"Range": "bytes=0-49", "If-Range": last_mod},
            )
            assert r_date_ok.status_code == 206
            assert r_date_ok.content == orig_bytes[:50]

            r_date_stale = client.get(
                f"/media/original/{asset_id}",
                headers={"Range": "bytes=0-49", "If-Range": "Wed, 21 Oct 2015 07:28:00 GMT"},
            )
            assert r_date_stale.status_code == 200
            assert r_date_stale.content == orig_bytes

        # 8. Zero FD leak window: creating StreamingResponse and dropping it without iterating leaks 0 FDs
        from starlette.requests import Request as StarletteRequest

        fd_dir = Path("/proc/self/fd")
        resolved_orig = str(img_path.resolve())
        if fd_dir.is_dir():
            def _count_open_orig_fds() -> int:
                count = 0
                for entry in fd_dir.iterdir():
                    try:
                        if os.readlink(entry) == resolved_orig:
                            count += 1
                    except OSError:
                        continue
                return count

            assert _count_open_orig_fds() == 0
            for _ in range(25):
                fake_req = StarletteRequest(
                    {
                        "type": "http",
                        "method": "GET",
                        "path": f"/media/original/{asset_id}",
                        "headers": [],
                        "query_string": b"",
                        "app": app,
                    }
                )
                resp = get_media_original(fake_req, asset_id)
                assert resp.status_code == 200
                del resp
            assert _count_open_orig_fds() == 0, "Leaked O_RDONLY file descriptors for original media!"
    finally:
        db.close()


# ============================================================================
# 5. Headless Reboot Keyring Lockout Fix (secrets.py)
# ============================================================================


def test_secrets_headless_reboot_preserves_resilient_keys_and_env_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    secrets_file = data_dir / "secrets.json"
    keyring_store: dict[tuple[str, str], str] = {}

    def _kr_set(svc: str, name: str, val: str) -> None:
        keyring_store[(svc, name)] = val

    def _kr_get(svc: str, name: str) -> str | None:
        return keyring_store.get((svc, name))

    monkeypatch.delenv("MIRRORMERE_HEADLESS_FALLBACK", raising=False)

    # 1. With unlocked desktop keyring, totp_encryption_key & tailscale_bearer_token STILL keep 0600 backup
    with (
        patch("mirrormere.secrets.keyring.set_password", side_effect=_kr_set),
        patch("mirrormere.secrets.keyring.get_password", side_effect=_kr_get),
    ):
        set_secret(TOTP_ENCRYPTION_KEY_NAME, "fernet-totp-key-abc123", data_dir=data_dir)
        set_secret(TAILSCALE_AUTH_TOKEN_NAME, "ts-bearer-token-xyz789", data_dir=data_dir)
        assert secrets_file.is_file()
        assert stat.S_IMODE(os.stat(secrets_file).st_mode) == 0o600

        # Non-resilient key without MIRRORMERE_HEADLESS_FALLBACK removes stale file copy when keyring succeeds
        set_secret(GEMINI_API_KEY_NAME, "gem-old-file", data_dir=data_dir, use_keyring=False)
        set_secret(GEMINI_API_KEY_NAME, "gem-keyring-only", data_dir=data_dir, use_keyring=True)

    # 2. Simulate headless systemd reboot where OS keyring is locked (raises KeyringLocked)
    with patch("mirrormere.secrets.keyring.get_password", side_effect=KeyringLocked("locked")):
        assert (
            get_secret(TOTP_ENCRYPTION_KEY_NAME, data_dir=data_dir, use_keyring=True)
            == "fernet-totp-key-abc123"
        )
        assert (
            get_secret(TAILSCALE_AUTH_TOKEN_NAME, data_dir=data_dir, use_keyring=True)
            == "ts-bearer-token-xyz789"
        )
        # gemini_api_key was intentionally keyring-only without MIRRORMERE_HEADLESS_FALLBACK
        assert get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=True) is None

    # 3. With MIRRORMERE_HEADLESS_FALLBACK=1, ALL set_secret() keys retain 0600 secrets.json backup
    monkeypatch.setenv("MIRRORMERE_HEADLESS_FALLBACK", "1")
    with patch("mirrormere.secrets.keyring.set_password", side_effect=_kr_set):
        set_secret(GEMINI_API_KEY_NAME, "gem-headless-safe-9999", data_dir=data_dir, use_keyring=True)
        assert stat.S_IMODE(os.stat(secrets_file).st_mode) == 0o600

    with patch("mirrormere.secrets.keyring.get_password", side_effect=KeyringLocked("locked")):
        assert (
            get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=True)
            == "gem-headless-safe-9999"
        )
