"""Regression tests for TOTP encryption at rest and HTTP security headers (CSP / X-Frame-Options)."""

from __future__ import annotations

import pyotp
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from mirrormere import auth as auth_core
from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database


def test_totp_secret_encrypted_at_rest_and_legacy_migration(tmp_path, monkeypatch) -> None:
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("MIRRORMERE_TOTP_KEY", key)
    monkeypatch.setenv("MIRRORMERE_DISABLE_KEYRING", "1")

    db = Database(tmp_path / "catalog.db")
    db.migrate()
    user = auth_core.create_user(
        db,
        username="alice",
        password="StrongPassword123!",
        display_name="Alice",
        role="admin",
    )

    # Enroll TOTP -> DB stores encrypted ciphertext (enc:v1:...), NOT plaintext Base32
    enrollment = auth_core.start_totp_enrollment(db, user["id"])
    raw_secret = enrollment["secret"]
    with db.read_conn() as conn:
        row = conn.execute("SELECT totp_secret FROM auth_users WHERE id = ?", (user["id"],)).fetchone()
    assert row is not None
    stored = str(row["totp_secret"])
    assert stored.startswith("enc:v1:")
    assert raw_secret not in stored

    # Confirm & verify TOTP code seamlessly
    code = pyotp.TOTP(raw_secret).now()
    recovery = auth_core.confirm_totp_enrollment(db, user["id"], code)
    assert len(recovery) == 8
    assert auth_core.verify_totp_or_recovery(db, user["id"], pyotp.TOTP(raw_secret).now()) is True

    # Simulate legacy plaintext row -> still verifies AND upgrades via migrate_plaintext_totp_secrets
    legacy_secret = pyotp.random_base32()
    with db.write_tx() as conn:
        conn.execute("UPDATE auth_users SET totp_secret = ? WHERE id = ?", (legacy_secret, user["id"]))
    assert auth_core.verify_totp_or_recovery(db, user["id"], pyotp.TOTP(legacy_secret).now()) is True

    upgraded = auth_core.migrate_plaintext_totp_secrets(db)
    assert upgraded == 1
    with db.read_conn() as conn:
        migrated_row = conn.execute("SELECT totp_secret FROM auth_users WHERE id = ?", (user["id"],)).fetchone()
    assert str(migrated_row["totp_secret"]).startswith("enc:v1:")
    assert auth_core.verify_totp_or_recovery(db, user["id"], pyotp.TOTP(legacy_secret).now()) is True


def test_security_middleware_emits_x_frame_options_and_csp(tmp_path) -> None:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    app = create_app(config=cfg, enable_theme_watcher=False, probe_llama_in_status=False)
    with TestClient(app) as client:
        res = client.get("/api/healthz")
        assert res.status_code == 200
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"
        assert res.headers.get("referrer-policy") == "same-origin"
        csp = res.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
