"""Phase 0 hardening tests: OCI Share Edge RCE prevention, atomic sync, cookie secrets,
unlock rate limiting, streaming ZIP, durable OCI revocation, remote export sandboxing,
os.pread range streaming, and OCI standby deployment invariants."""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.routes import sharing as sharing_routes
from mirrormere.config import BootstrapConfig, get_repo_root
from mirrormere.db.connection import Database, open_read_connection
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.worker.handlers import share_edge


def _make_test_env(tmp_path: Path) -> tuple[FastAPI, BootstrapConfig, Database]:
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


def _write_jpeg(path: Path, size: tuple[int, int] = (800, 600), color: tuple[int, int, int] = (90, 120, 150)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=90)
    return path


def _seed_photo(db: Database, lib_root: Path, filename: str = "sample.jpg") -> int:
    lib_root.mkdir(parents=True, exist_ok=True)
    _write_jpeg(lib_root / filename)
    stem, ext = filename.rsplit(".", 1)
    with db.write_tx() as conn:
        lib = conn.execute(
            "SELECT id FROM libraries WHERE root_path = ?",
            (str(lib_root),),
        ).fetchone()
        if lib is None:
            lib = conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Main", str(lib_root)),
            ).fetchone()
        assert lib is not None
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                status
            )
            VALUES (?, ?, '', ?, ?, ?, 'photo', 'image/jpeg', 16384, 1,
                    800, 600, 1.3333, '2026-10-01T12:00:00.000Z', 2026, 10, 1, 'active')
            RETURNING id
            """,
            (int(lib["id"]), filename, filename, stem, ext),
        ).fetchone()
    assert row is not None
    return int(row["id"])


# ============================================================================
# 1. OCI Share Edge SSH Option Injection / RCE & Atomic Staging Sync
# ============================================================================


def test_oci_edge_config_ignores_sqlite_app_settings_and_validates_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, _cfg, db = _make_test_env(tmp_path)
    try:
        monkeypatch.delenv("MIRRORMERE_OCI_HOST", raising=False)
        monkeypatch.delenv("MIRRORMERE_OCI_SHARES_DIR", raising=False)
        monkeypatch.delenv("MIRRORMERE_OCI_SSH_KEY", raising=False)
        monkeypatch.delenv("MIRRORMERE_PUBLIC_ORIGIN", raising=False)

        # Inject malicious OCI SSH parameters directly into mutable SQLite app_settings
        with db.write_tx() as wconn:
            for k, v in (
                ("oci_share_host", "-oProxyCommand=touch /tmp/pwned"),
                ("oci_share_dir", "/opt/shares; rm -rf /"),
                ("oci_share_ssh_key", "-oPermitLocalCommand=yes"),
            ):
                wconn.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_at)
                    VALUES (?, ?, '2026-10-01T00:00:00.000Z')
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                    """,
                    (k, v),
                )

        cfg = share_edge.get_oci_edge_config(db)
        assert cfg.oci_host is None
        assert cfg.oci_ssh_key is None
        assert cfg.oci_shares_dir == "/opt/mirrormere-edge/shares"
        assert cfg.is_push_configured is False

        # Strictly valid env vars work
        monkeypatch.setenv("MIRRORMERE_OCI_HOST", "ubuntu@100.64.1.25")
        monkeypatch.setenv("MIRRORMERE_OCI_SHARES_DIR", "/opt/mirrormere-edge/shares")
        monkeypatch.setenv("MIRRORMERE_OCI_SSH_KEY", str(tmp_path / "id_ed25519"))
        cfg_ok = share_edge.get_oci_edge_config(db)
        assert cfg_ok.oci_host == "ubuntu@100.64.1.25"
        assert cfg_ok.oci_shares_dir == "/opt/mirrormere-edge/shares"
        assert cfg_ok.is_push_configured is True

        # Malicious env vars are rejected
        for bad_host in (
            "-oProxyCommand=id",
            "--option=foo",
            "ubuntu@-oProxyCommand=id",
            "ubuntu@host;id",
            "ubuntu@host name",
            "ubuntu@host$(id)",
            "ubuntu@",
            "@host",
            "",
        ):
            with pytest.raises(ValueError):
                share_edge.validate_oci_host(bad_host)

        for good_host in ("ubuntu@100.64.1.25", "edge.mirrormere.app", "deploy@2001:db8::1"):
            assert share_edge.validate_oci_host(good_host) == good_host

        for bad_dir in (
            "",
            "relative/path",
            "/",
            "/opt/mirrormere/../etc",
            "/opt/shares;id",
            "/opt/my shares",
            "/opt/shares$(whoami)",
            "-opt/shares",
        ):
            with pytest.raises(ValueError):
                share_edge.validate_oci_shares_dir(bad_dir)

        assert share_edge.validate_oci_shares_dir("/opt/mirrormere-edge/shares/") == "/opt/mirrormere-edge/shares"

        for bad_key in ("", "-oProxyCommand=id", "/tmp/key\n-oEvil=1"):
            with pytest.raises(ValueError):
                share_edge.validate_oci_ssh_key(bad_key)

        monkeypatch.setenv("MIRRORMERE_OCI_HOST", "-oProxyCommand=id")
        cfg_bad_env = share_edge.get_oci_edge_config(db)
        assert cfg_bad_env.oci_host is None
        assert cfg_bad_env.is_push_configured is False
    finally:
        db.close()


def test_sync_share_bundle_to_oci_blocks_injection_and_uses_atomic_staging_mv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, cfg, db = _make_test_env(tmp_path)
    try:
        a1 = _seed_photo(db, tmp_path / "photos", "alpine.jpg")
        with db.write_tx() as wconn:
            link = sharing_q.create_shared_link(
                wconn,
                title="Protected Edge Album",
                asset_ids=[a1],
                slug="alpine-trip",
                password_hash=sharing_q.hash_share_password("secret-pw-99"),
            )
        token = str(link["token"])
        share_edge.build_share_bundle(db, cfg, int(link["id"]))

        recorded_cmds: list[list[str]] = []

        def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            recorded_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(share_edge.shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(share_edge.subprocess, "run", _fake_run)

        # 1. Malicious OciEdgeConfig NEVER invokes subprocess
        bad_cfg = share_edge.OciEdgeConfig(
            public_origin=None,
            oci_host="-oProxyCommand=id",
            oci_shares_dir="/opt/mirrormere-edge/shares",
            oci_ssh_key=None,
        )
        ok, msg = share_edge.sync_share_bundle_to_oci(cfg, token=token, edge_cfg=bad_cfg)
        assert ok is False
        assert "Invalid" in msg
        assert recorded_cmds == []

        bad_dir_cfg = share_edge.OciEdgeConfig(
            public_origin=None,
            oci_host="ubuntu@100.64.1.25",
            oci_shares_dir="/opt/shares;touch /tmp/pwn",
            oci_ssh_key=None,
        )
        ok2, _ = share_edge.sync_share_bundle_to_oci(cfg, token=token, edge_cfg=bad_dir_cfg)
        assert ok2 is False
        assert recorded_cmds == []

        # 2. Valid push stages into .tmp.{token}.{pid}, syncs .auth.json as 0640, swaps via mv, uses "--"
        good_cfg = share_edge.OciEdgeConfig(
            public_origin="https://mirrormere.app",
            oci_host="ubuntu@100.64.1.25",
            oci_shares_dir="/opt/mirrormere-edge/shares",
            oci_ssh_key=str(tmp_path / "oci_key"),
        )
        ok3, msg3 = share_edge.sync_share_bundle_to_oci(cfg, token=token, edge_cfg=good_cfg)
        assert ok3 is True, msg3
        assert len(recorded_cmds) == 5

        # Every ssh call passes "--" immediately before host; every rsync passes "--" before src/dst
        for cmd in recorded_cmds:
            assert "--" in cmd, f"Missing '--' separator in command: {cmd}"
            sep_idx = cmd.index("--")
            if cmd[0].endswith("ssh"):
                assert cmd[sep_idx + 1] == "ubuntu@100.64.1.25"
            elif cmd[0].endswith("rsync"):
                assert len(cmd) == sep_idx + 3

        staging_fragment = f"/opt/mirrormere-edge/shares/.tmp.{token}.{os.getpid()}"
        live_fragment = f"/opt/mirrormere-edge/shares/{token}"

        # Cmd 0: ssh mkdir staging
        assert staging_fragment in recorded_cmds[0][-1]
        # Cmd 1: rsync public bundle to staging excluding .auth.json
        assert "--exclude" in recorded_cmds[1]
        assert ".auth.json" in recorded_cmds[1]
        assert recorded_cmds[1][-1] == f"ubuntu@100.64.1.25:{staging_fragment}/"
        # Cmd 2: rsync .auth.json with restricted 0640 (no Fo=r!)
        assert "--chmod=Fu=rw,Fg=r,Fo=" in recorded_cmds[2]
        assert recorded_cmds[2][-1] == f"ubuntu@100.64.1.25:{staging_fragment}/.auth.json"
        # Cmd 3: atomic swap via ssh mv from staging -> live
        swap_shell = recorded_cmds[3][-1]
        assert "mv " in swap_shell
        assert staging_fragment in swap_shell
        assert live_fragment in swap_shell
        # Cmd 4: _slugs.json sync
        assert recorded_cmds[4][-1] == "ubuntu@100.64.1.25:/opt/mirrormere-edge/shares/_slugs.json"

        # 3. Failure during rsync cleans up remote staging directory
        recorded_cmds.clear()

        def _failing_rsync(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            recorded_cmds.append(list(cmd))
            if cmd[0].endswith("rsync"):
                return subprocess.CompletedProcess(cmd, 23, stdout="", stderr="disk full")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(share_edge.subprocess, "run", _failing_rsync)
        ok_fail, err_fail = share_edge.sync_share_bundle_to_oci(cfg, token=token, edge_cfg=good_cfg)
        assert ok_fail is False
        assert "disk full" in err_fail
        assert any(
            c[0].endswith("ssh") and "rm -rf" in c[-1] and staging_fragment in c[-1]
            for c in recorded_cmds
        )
    finally:
        db.close()


def test_bundle_strips_password_hash_writes_0600_auth_json_and_locks_slugs(tmp_path: Path) -> None:
    _app, cfg, db = _make_test_env(tmp_path)
    try:
        a1 = _seed_photo(db, tmp_path / "photos", "vault.jpg")
        with db.write_tx() as wconn:
            link = sharing_q.create_shared_link(
                wconn,
                title="Vault Album",
                asset_ids=[a1],
                slug="vault-2026",
                password_hash=sharing_q.hash_share_password("top-secret-password"),
            )
        token = str(link["token"])
        share_edge.build_share_bundle(db, cfg, int(link["id"]))

        bundle_dir = cfg.shares_dir / token
        manifest_raw = (bundle_dir / "manifest.json").read_text(encoding="utf-8")
        manifest = json.loads(manifest_raw)
        assert manifest["has_password"] is True
        assert "password_hash" not in manifest
        assert "pbkdf2_sha256" not in manifest_raw

        auth_path = bundle_dir / ".auth.json"
        assert auth_path.is_file()
        assert stat.S_IMODE(auth_path.stat().st_mode) == 0o600
        auth_data = json.loads(auth_path.read_text(encoding="utf-8"))
        assert auth_data["password_hash"].startswith("pbkdf2_sha256$")

        # load_edge_manifest transparently attaches password_hash from .auth.json
        loaded = share_edge.load_edge_manifest(cfg.shares_dir, "vault-2026")
        assert loaded is not None
        loaded_manifest, _ = loaded
        assert loaded_manifest["password_hash"] == auth_data["password_hash"]

        # Concurrent _update_slugs_index writes under fcntl.flock lose zero entries
        def _write_slug(idx: int) -> None:
            share_edge._update_slugs_index(
                cfg.shares_dir,
                slug=f"concurrent-slug-{idx}",
                token=f"tok_{idx:03d}_abcdef",
                remove=False,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_write_slug, range(24)))

        slugs_map = json.loads((cfg.shares_dir / "_slugs.json").read_text(encoding="utf-8"))
        assert slugs_map["vault-2026"] == token
        for idx in range(24):
            assert slugs_map[f"concurrent-slug-{idx}"] == f"tok_{idx:03d}_abcdef"

        # mark_bundle_revoked_locally removes revoked slug and deletes .auth.json
        share_edge.mark_bundle_revoked_locally(cfg, token=token, slug="vault-2026")
        assert not auth_path.exists()
        slugs_after = json.loads((cfg.shares_dir / "_slugs.json").read_text(encoding="utf-8"))
        assert "vault-2026" not in slugs_after
        assert len(slugs_after) == 24
        revoked_manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
        assert revoked_manifest["status"] == "revoked"
        assert "password_hash" not in revoked_manifest
    finally:
        db.close()


# ============================================================================
# 2. Cookie Secret Derivation, Rate Limiting, Streaming ZIP, Durable Revoke,
#    Remote Export Sandboxing, and os.pread Range Streaming
# ============================================================================


def test_unlock_cookie_uses_dedicated_server_secret_and_rejects_password_hash_forgery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MIRRORMERE_SHARE_COOKIE_SECRET", raising=False)
    monkeypatch.delenv("MIRRORMERE_TOTP_KEY", raising=False)

    data_a = tmp_path / "data_a"
    data_b = tmp_path / "data_b"
    data_a.mkdir()
    data_b.mkdir()

    token = "share-token-abc123456"
    pw_hash = sharing_q.hash_share_password("family-secret")

    # Attacker knowing token + password_hash tries legacy forgery HMAC(password_hash, ...)
    legacy_forged = hmac.new(
        pw_hash.encode("utf-8"),
        f"mm-share-unlock:{token}".encode(),
        hashlib.sha256,
    ).hexdigest()
    assert not sharing_q.verify_unlock_cookie_value(
        legacy_forged,
        token=token,
        password_hash=pw_hash,
        data_dir=data_a,
    )

    # Persistent 0600 DATA_DIR/.share_cookie_secret is created and bound per server
    cookie_a = sharing_q.make_unlock_cookie_value(token, pw_hash, data_dir=data_a)
    secret_file = data_a / ".share_cookie_secret"
    assert secret_file.is_file()
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert cookie_a != legacy_forged
    assert sharing_q.verify_unlock_cookie_value(cookie_a, token=token, password_hash=pw_hash, data_dir=data_a)
    # Different DATA_DIR has different server secret -> rejected
    assert not sharing_q.verify_unlock_cookie_value(cookie_a, token=token, password_hash=pw_hash, data_dir=data_b)

    # Shared MIRRORMERE_SHARE_COOKIE_SECRET enables seamless Homelab <-> OCI Standby verification
    monkeypatch.setenv("MIRRORMERE_SHARE_COOKIE_SECRET", "shared-edge-cookie-secret-2026-abcdef")
    shared_cookie = sharing_q.make_unlock_cookie_value(token, pw_hash, data_dir=data_a)
    assert sharing_q.verify_unlock_cookie_value(
        shared_cookie,
        token=token,
        password_hash=pw_hash,
        data_dir=data_b,
        read_only=True,
    )

    # Changing password invalidates previously issued cookie
    other_pw_hash = sharing_q.hash_share_password("rotated-secret")
    assert not sharing_q.verify_unlock_cookie_value(
        shared_cookie,
        token=token,
        password_hash=other_pw_hash,
        data_dir=data_b,
        read_only=True,
    )

    # MIRRORMERE_TOTP_KEY fallback works when MIRRORMERE_SHARE_COOKIE_SECRET is unset
    monkeypatch.delenv("MIRRORMERE_SHARE_COOKIE_SECRET", raising=False)
    monkeypatch.setenv("MIRRORMERE_TOTP_KEY", "totp-key-fallback-value-123456")
    totp_cookie = sharing_q.make_unlock_cookie_value(token, pw_hash, data_dir=data_a)
    assert totp_cookie != shared_cookie
    assert totp_cookie != legacy_forged
    assert sharing_q.verify_unlock_cookie_value(
        totp_cookie,
        token=token,
        password_hash=pw_hash,
        data_dir=data_b,
        read_only=True,
    )


def test_unlock_rate_limiting_and_query_string_password_rejection(tmp_path: Path) -> None:
    app, _cfg, db = _make_test_env(tmp_path)
    app.state.share_unlock_limiter = sharing_routes.ShareUnlockRateLimiter(
        max_per_ip_token=3,
        max_per_ip=10,
        max_per_token=20,
        window_sec=300.0,
    )
    try:
        a1 = _seed_photo(db, tmp_path / "photos", "secret.jpg")
        with TestClient(app) as client:
            res = client.post(
                "/api/share/links",
                json={
                    "title": "Locked Gallery",
                    "slug": "locked-gallery",
                    "asset_ids": [a1],
                    "password": "correct-password-123",
                    "allow_download": True,
                    "allow_favorites": True,
                },
            )
            assert res.status_code == 200
            token = res.json()["token"]

            # 1. ?p= query string password NEVER unlocks any public share route
            page = client.get(f"/s/{token}?p=correct-password-123")
            assert page.status_code == 200
            assert "password-protected" in page.text
            assert f"mm_share_{token[:12]}" not in page.cookies

            assert client.get(f"/s/{token}/media/{a1}?p=correct-password-123").status_code == 401
            assert client.get(f"/s/{token}/download.zip?p=correct-password-123").status_code == 401
            assert client.get(f"/s/{token}/favorites?p=correct-password-123").status_code == 401

            # 2. Per-IP + per-token rate limit triggers 429 across token & vanity slug aliases
            ip_a = {"X-Forwarded-For": "203.0.113.10"}
            assert client.post(f"/s/{token}/unlock", headers=ip_a, json={"password": "bad1"}).status_code == 401
            assert client.post("/s/locked-gallery/unlock", headers=ip_a, json={"password": "bad2"}).status_code == 401
            assert client.post(f"/s/{token}/unlock", headers=ip_a, json={"password": "bad3"}).status_code == 401

            # 4th attempt from same IP is blocked with 429 + Retry-After (even with correct password!)
            blocked_json = client.post(
                f"/s/{token}/unlock",
                headers=ip_a,
                json={"password": "correct-password-123"},
            )
            assert blocked_json.status_code == 429
            assert int(blocked_json.headers["retry-after"]) >= 1
            assert blocked_json.headers["cache-control"] == "no-store"

            # HTML form variant also returns 429
            blocked_form = client.post(
                f"/s/{token}/unlock",
                headers=ip_a,
                data={"password": "correct-password-123"},
            )
            assert blocked_form.status_code == 429
            assert int(blocked_form.headers["retry-after"]) >= 1

            # Distinct client IP is NOT blocked and unlocks cleanly
            ip_b = {"X-Forwarded-For": "198.51.100.42"}
            ok_unlock = client.post(
                f"/s/{token}/unlock",
                headers=ip_b,
                json={"password": "correct-password-123"},
            )
            assert ok_unlock.status_code == 200
            assert ok_unlock.json()["unlocked"] is True
    finally:
        db.close()


def test_public_download_zip_streams_via_temp_file_zip_stored_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _cfg, db = _make_test_env(tmp_path)
    zip_tmp_dir = tmp_path / "zip_scratch"
    zip_tmp_dir.mkdir()
    created_temp_paths: list[Path] = []
    real_ntf = tempfile.NamedTemporaryFile

    def _tracking_ntf(*args: Any, **kwargs: Any):
        kwargs["dir"] = str(zip_tmp_dir)
        fh = real_ntf(*args, **kwargs)
        created_temp_paths.append(Path(fh.name))
        return fh

    monkeypatch.setattr(sharing_routes.tempfile, "NamedTemporaryFile", _tracking_ntf)

    try:
        a1 = _seed_photo(db, tmp_path / "photos", "one.jpg")
        a2 = _seed_photo(db, tmp_path / "photos", "two.jpg")
        with TestClient(app) as client:
            res = client.post(
                "/api/share/links",
                json={"title": "Big Album", "asset_ids": [a1, a2], "allow_download": True},
            )
            assert res.status_code == 200
            token = res.json()["token"]

            z_resp = client.get(f"/s/{token}/download.zip")
            assert z_resp.status_code == 200
            assert z_resp.headers["content-type"] == "application/zip"
            assert "Big Album.zip" in z_resp.headers["content-disposition"]
            assert int(z_resp.headers["content-length"]) == len(z_resp.content)

            with zipfile.ZipFile(io.BytesIO(z_resp.content)) as zf:
                infos = {zi.filename: zi for zi in zf.infolist()}
                assert set(infos.keys()) == {"one.jpg", "two.jpg"}
                for zi in infos.values():
                    assert zi.compress_type == zipfile.ZIP_STORED

            # Temp file was used (not in-memory BytesIO) AND cleaned up via BackgroundTask
            assert len(created_temp_paths) == 1
            assert not created_temp_paths[0].exists()
            assert list(zip_tmp_dir.iterdir()) == []
    finally:
        db.close()


def test_durable_oci_revocation_tracking_warning_and_retry_helper(tmp_path: Path) -> None:
    app, cfg, db = _make_test_env(tmp_path / "primary")
    standby_app, standby_cfg, standby_db = _make_test_env(tmp_path / "standby")
    standby_app.state.read_only_mode = True

    edge_online = {"ok": True, "raise_exc": False}

    def _mock_publisher(src_cfg: BootstrapConfig, tok: str) -> tuple[bool, str]:
        if edge_online["raise_exc"]:
            raise RuntimeError("SSH connection reset by peer")
        if not edge_online["ok"]:
            return False, "OCI VPS unreachable"
        src = src_cfg.shares_dir / tok
        dst = standby_cfg.shares_dir / tok
        standby_cfg.shares_dir.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst)
        if src.is_dir():
            shutil.copytree(src, dst)
        slugs_src = src_cfg.shares_dir / "_slugs.json"
        if slugs_src.is_file():
            shutil.copy2(slugs_src, standby_cfg.shares_dir / "_slugs.json")
        return True, "Synced to mock OCI"

    app.state.oci_edge_publisher = _mock_publisher

    try:
        a1 = _seed_photo(db, tmp_path / "photos", "beach.jpg")
        with TestClient(app) as client, TestClient(standby_app) as oci_client:
            created = client.post(
                "/api/share/links",
                json={"title": "Beach Day", "slug": "beach-day", "asset_ids": [a1]},
            )
            assert created.status_code == 200
            link = created.json()
            token = link["token"]
            assert link["edge_status"] == "synced"
            assert oci_client.get(f"/s/{token}").status_code == 200

            # Simulate OCI network exception during DELETE revocation
            edge_online["raise_exc"] = True
            rev_resp = client.delete(f"/api/share/links/{link['id']}")
            assert rev_resp.status_code == 200
            rev_body = rev_resp.json()
            assert rev_body["status"] == "revoked"
            assert rev_body["edge_status"] == "error"
            assert rev_body["edge_sync_status"] == "pending_revoke"
            assert rev_body["edge_error"].startswith("pending_revoke:")
            assert rev_body["warning"] is not None
            assert "pending_revoke" in rev_body["warning"]

            # Durable marker file exists with 0600 permissions
            pending_file = cfg.shares_dir / ".pending_revocations.json"
            assert pending_file.is_file()
            assert stat.S_IMODE(pending_file.stat().st_mode) == 0o600
            pending_list = share_edge.list_pending_edge_revocations(cfg.shares_dir)
            assert len(pending_list) == 1
            assert pending_list[0]["token"] == token

            # While offline, retry reports failure and keeps pending state
            edge_online["raise_exc"] = False
            edge_online["ok"] = False
            retry_fail = client.post("/api/share/links/retry-revocations")
            assert retry_fail.status_code == 200
            assert retry_fail.json() == {
                "attempted": 1,
                "succeeded": 0,
                "failed": 1,
                "pending_tokens": [token],
            }

            # Once OCI comes back, retry pushes revocation, clears marker, and OCI returns 410 Gone
            edge_online["ok"] = True
            retry_ok = client.post("/api/share/links/retry-revocations")
            assert retry_ok.status_code == 200
            assert retry_ok.json() == {
                "attempted": 1,
                "succeeded": 1,
                "failed": 0,
                "pending_tokens": [],
            }
            assert share_edge.list_pending_edge_revocations(cfg.shares_dir) == []
            assert oci_client.get(f"/s/{token}").status_code == 410

            links_after = client.get("/api/share/links").json()["links"]
            assert links_after[0]["edge_status"] == "synced"
            assert links_after[0]["edge_sync_status"] == "synced"
            assert links_after[0]["edge_error"] is None
    finally:
        db.close()
        standby_db.close()


def test_remote_export_and_publish_restrict_output_dir_to_exports(tmp_path: Path) -> None:
    app, cfg, db = _make_test_env(tmp_path)
    try:
        a1 = _seed_photo(db, tmp_path / "photos", "sunset.jpg")
        outside_dir = tmp_path / "outside_host_dir"
        traversal_dir = str(cfg.data_dir / "exports" / ".." / "escaped_dir")
        inside_dir = cfg.data_dir / "exports" / "remote_allowed"
        remote_hdrs = {"Host": "mirrormere.app"}
        edge_hdrs = {"X-Mirrormere-Edge": "1"}

        with TestClient(app) as client:
            # 1. Remote /api/share/export outside DATA_DIR/exports is blocked (403) without creating dir
            r1 = client.post(
                "/api/share/export",
                headers=remote_hdrs,
                json={"asset_ids": [a1], "mode": "folder", "output_dir": str(outside_dir)},
            )
            assert r1.status_code == 403
            assert not outside_dir.exists()

            r_trav = client.post(
                "/api/share/export",
                headers=edge_hdrs,
                json={"asset_ids": [a1], "mode": "folder", "output_dir": traversal_dir},
            )
            assert r_trav.status_code == 403
            assert not (cfg.data_dir / "escaped_dir").exists()

            # 2. Remote /api/share/export inside DATA_DIR/exports succeeds
            r_ok = client.post(
                "/api/share/export",
                headers=remote_hdrs,
                json={"asset_ids": [a1], "mode": "folder", "output_dir": str(inside_dir)},
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["exported_count"] == 1

            # 3. Remote /api/share/publish blocks outside output_dir for encrypted_gallery & self_hosted_static
            for provider in ("encrypted_gallery", "self_hosted_static"):
                p_bad = client.post(
                    "/api/share/publish",
                    headers=remote_hdrs,
                    json={
                        "provider": provider,
                        "title": "Blocked Remote Publish",
                        "asset_ids": [a1],
                        "output_dir": str(outside_dir),
                        "password": "vault-password" if provider == "encrypted_gallery" else None,
                    },
                )
                assert p_bad.status_code == 403
                assert not outside_dir.exists()

            # Remote creating a destination with outside output_dir is also rejected
            d_bad = client.post(
                "/api/share/destinations",
                headers=remote_hdrs,
                json={
                    "name": "Evil Static",
                    "provider": "self_hosted_static",
                    "config": {"output_dir": str(outside_dir)},
                },
            )
            assert d_bad.status_code == 403

            # Remote publish inside DATA_DIR/exports succeeds
            p_ok = client.post(
                "/api/share/publish",
                headers=remote_hdrs,
                json={
                    "provider": "self_hosted_static",
                    "title": "Allowed Remote Static",
                    "asset_ids": [a1],
                    "output_dir": str(cfg.data_dir / "exports" / "remote_static_ok"),
                },
            )
            assert p_ok.status_code == 200

            # 4. Local loopback desktop export to custom folder remains allowed
            local_custom = tmp_path / "desktop_custom_export"
            r_local = client.post(
                "/api/share/export",
                headers={"Host": "127.0.0.1:8742"},
                json={"asset_ids": [a1], "mode": "folder", "output_dir": str(local_custom)},
            )
            assert r_local.status_code == 200
            assert local_custom.is_dir()
    finally:
        db.close()


def test_stream_file_range_uses_os_pread_and_416_includes_accept_ranges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = bytes(range(256)) * 4  # 1024 bytes
    media_file = tmp_path / "clip.mp4"
    media_file.write_bytes(payload)

    # 1. Invalid / unsatisfiable range returns 416 with Accept-Ranges: bytes + Content-Range
    resp_416 = sharing_routes._stream_file_range(
        media_file,
        media_type="video/mp4",
        range_header="bytes=9999-10000",
        extra_headers={"Cache-Control": "no-store"},
    )
    assert resp_416.status_code == 416
    assert resp_416.headers["accept-ranges"] == "bytes"
    assert resp_416.headers["content-range"] == "bytes */1024"

    # 2. Valid range streams via os.pread (never os.lseek/os.read)
    pread_calls: list[tuple[int, int]] = []
    real_pread = os.pread

    def _spy_pread(fd: int, size: int, offset: int) -> bytes:
        pread_calls.append((size, offset))
        return real_pread(fd, size, offset)

    monkeypatch.setattr(sharing_routes.os, "pread", _spy_pread)

    resp_206 = sharing_routes._stream_file_range(
        media_file,
        media_type="video/mp4",
        range_header="bytes=100-199",
        extra_headers={"Cache-Control": "no-store"},
    )
    assert resp_206.status_code == 206
    assert resp_206.headers["accept-ranges"] == "bytes"
    assert resp_206.headers["content-range"] == "bytes 100-199/1024"
    assert resp_206.headers["content-length"] == "100"

    # Consume streaming response via FastAPI TestClient
    mini = FastAPI()

    @mini.get("/clip")
    def _serve_clip() -> Any:
        return resp_206

    with TestClient(mini) as client:
        r = client.get("/clip")
        assert r.status_code == 206
        assert r.content == payload[100:200]
    assert len(pread_calls) >= 1
    assert pread_calls[0][1] == 100


# ============================================================================
# 3. OCI Standby Sync Script, Compose, .env.example, Dockerfile, Nginx & Boot
# ============================================================================


def test_oci_deploy_configs_and_standby_readonly_mount_invariants(tmp_path: Path) -> None:
    repo = get_repo_root()
    oci_dir = repo / "deploy" / "oci"

    # 1. sync-standby.sh passes bash -n and obeys all SQLite / cache / security invariants
    sync_sh = oci_dir / "sync-standby.sh"
    bash_check = subprocess.run(["bash", "-n", str(sync_sh)], capture_output=True, text=True, check=False)
    assert bash_check.returncode == 0, bash_check.stderr
    sync_text = sync_sh.read_text(encoding="utf-8")
    exec_lines = [
        ln.strip()
        for ln in sync_text.splitlines()
        if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("echo ")
    ]
    exec_body = "\n".join(exec_lines)
    assert "mktemp -d" in exec_body
    assert "chmod 700" in exec_body
    assert "/tmp/mirrormere-standby-catalog.db" not in sync_text
    assert "chown" not in exec_body
    assert "--inplace" not in exec_body
    assert "catalog.db.new" in exec_body
    assert "catalog.db-wal" in exec_body
    assert "catalog.db-shm" in exec_body
    assert "PRAGMA journal_mode=DELETE" in exec_body
    for required_subdir in ("proxies", "faces", "face_crops", "video_sprites", "video_keyframes", "masks"):
        assert required_subdir in exec_body
    assert "--delete" in exec_body

    # 2. compose.yml mounts /data:ro and wires TOTP + SHARE_COOKIE secrets
    compose_text = (oci_dir / "compose.yml").read_text(encoding="utf-8")
    assert "/opt/mirrormere-edge/data:/data:ro" in compose_text
    assert "MIRRORMERE_TOTP_KEY=" in compose_text
    assert "MIRRORMERE_SHARE_COOKIE_SECRET=" in compose_text

    # 3. .env.example documents both failover secrets cleanly
    env_example = oci_dir / ".env.example"
    assert env_example.is_file()
    env_text = env_example.read_text(encoding="utf-8")
    assert "MIRRORMERE_TOTP_KEY=" in env_text
    assert "MIRRORMERE_SHARE_COOKIE_SECRET=" in env_text
    assert "HOME_TAILSCALE_IP=" in env_text

    # 4. Dockerfile.standby explicitly declares cryptography and drops google-genai bloat
    dockerfile_text = (oci_dir / "Dockerfile.standby").read_text(encoding="utf-8")
    assert '"cryptography>=43.0.0"' in dockerfile_text
    assert "google-genai" not in dockerfile_text

    # 5. nginx.conf.template disables server_tokens and blocks hidden dotfiles under /s/
    nginx_text = (oci_dir / "nginx.conf.template").read_text(encoding="utf-8")
    assert "server_tokens off;" in nginx_text
    assert r"location ~ ^/s/(.*/)?\." in nginx_text

    # 6. Verify DELETE-journal snapshot opens cleanly on a strict read-only (0555) /data dir
    src_cfg = BootstrapConfig(
        data_dir=tmp_path / "src_data",
        cache_dir=tmp_path / "src_cache",
        config_dir=tmp_path / "src_cfg",
    )
    src_cfg.ensure_directories()
    src_db = Database(src_cfg.catalog_db_path)
    src_db.migrate(backups_dir=src_cfg.backups_dir)
    src_db.close()

    ro_data = tmp_path / "ro_data"
    ro_data.mkdir()
    snap_path = ro_data / "catalog.db"
    c_src = sqlite3.connect(src_cfg.catalog_db_path)
    c_dst = sqlite3.connect(snap_path)
    c_src.backup(c_dst)
    c_dst.execute("PRAGMA journal_mode=DELETE;")
    c_dst.close()
    c_src.close()

    os.chmod(snap_path, 0o444)
    os.chmod(ro_data, 0o555)
    try:
        rconn = open_read_connection(snap_path)
        assert rconn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] >= 15
        rconn.close()

        # Boot full FastAPI app in read_only_mode against the 0555 /data:ro directory
        ro_cfg = BootstrapConfig(
            data_dir=ro_data,
            cache_dir=tmp_path / "ro_cache",
            config_dir=tmp_path / "ro_cfg",
        )
        ro_db = Database(snap_path)
        standby_app = create_app(
            config=ro_cfg,
            db=ro_db,
            read_only_mode=True,
            allow_test_hosts=True,
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            pipeline_sse_interval_sec=0.0,
        )
        try:
            with TestClient(standby_app) as standby_client:
                hz = standby_client.get("/api/healthz")
                assert hz.status_code == 200
                assert hz.json()["read_only"] is True
        finally:
            ro_db.close()
    finally:
        os.chmod(ro_data, 0o755)
        os.chmod(snap_path, 0o644)
