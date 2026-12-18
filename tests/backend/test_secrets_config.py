"""Tests for write-only secrets storage (0600 fallback + keyring) and bootstrap/hardware config."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from keyring.errors import NoKeyringError

from mirrormere.config import (
    BootstrapConfig,
    detect_hardware_profile,
    load_bootstrap_config,
    save_bootstrap_config,
)
from mirrormere.secrets import (
    GEMINI_API_KEY_NAME,
    delete_secret,
    get_secret,
    get_secret_status,
    mask_secret_hint,
    set_secret,
)


def test_secret_masking_never_exposes_plaintext() -> None:
    raw_key = "AIzaSySuperSecretExampleKey1234a1b2"
    hint = mask_secret_hint(raw_key)
    assert hint == "...a1b2"
    assert "AIzaSy" not in hint
    assert raw_key not in hint
    assert mask_secret_hint("") is None
    assert mask_secret_hint(None) is None
    assert mask_secret_hint("abc") == "..."


def test_secrets_fallback_permissions_and_lifecycle(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    secrets_file = data_dir / "secrets.json"

    # Empty initially
    status0 = get_secret_status(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=False)
    assert status0.configured is False
    assert status0.hint is None

    # Store secret in fallback mode
    raw_key = "AIzaSyExampleToken9988a1b2"
    status1 = set_secret(GEMINI_API_KEY_NAME, raw_key, data_dir=data_dir, use_keyring=False)
    assert status1.configured is True
    assert status1.hint == "...a1b2"

    # Verify strict 0600 permissions on DATA_DIR/secrets.json
    assert secrets_file.is_file()
    mode = stat.S_IMODE(os.stat(secrets_file).st_mode)
    assert mode == 0o600

    # Status remains write-only masked; internal get_secret retrieves plaintext
    status2 = get_secret_status(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=False)
    assert status2.configured is True
    assert status2.hint == "...a1b2"
    assert raw_key not in status2.model_dump_json()
    assert get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=False) == raw_key

    # Delete secret cleanly
    status3 = delete_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=False)
    assert status3.configured is False
    assert status3.hint is None
    assert get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=False) is None


def test_secrets_automatic_fallback_when_keyring_unavailable(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    with (
        patch("mirrormere.secrets.keyring.set_password", side_effect=NoKeyringError("none")),
        patch("mirrormere.secrets.keyring.get_password", side_effect=NoKeyringError("none")),
        patch("mirrormere.secrets.keyring.delete_password", side_effect=NoKeyringError("none")),
    ):
        st = set_secret(GEMINI_API_KEY_NAME, "test-secret-z9y8", data_dir=data_dir, use_keyring=True)
        assert st.configured is True
        assert st.hint == "...z9y8"
        assert (data_dir / "secrets.json").is_file()
        assert get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=True) == (
            "test-secret-z9y8"
        )
        delete_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=True)
        assert get_secret(GEMINI_API_KEY_NAME, data_dir=data_dir, use_keyring=True) is None


def test_secrets_rejects_empty_value(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        set_secret(GEMINI_API_KEY_NAME, "   ", data_dir=tmp_path, use_keyring=False)


def test_bootstrap_config_roundtrip_and_env_overrides(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"

    cfg = BootstrapConfig(
        data_dir=data_dir,
        cache_dir=cache_dir,
        bind_host="127.0.0.1",
        port=8799,
        config_dir=cfg_dir,
    )
    saved = save_bootstrap_config(cfg)
    assert saved == cfg_dir / "bootstrap.toml"

    loaded = load_bootstrap_config(config_dir=cfg_dir, env={})
    assert loaded.data_dir == data_dir
    assert loaded.cache_dir == cache_dir
    assert loaded.bind_host == "127.0.0.1"
    assert loaded.port == 8799
    assert loaded.env_overrides == frozenset()

    # Env vars override bootstrap.toml and record override keys
    override_data = tmp_path / "env_data"
    overridden = load_bootstrap_config(
        config_dir=cfg_dir,
        env={
            "MIRRORMERE_DATA_DIR": str(override_data),
            "MIRRORMERE_PORT": "9001",
        },
    )
    assert overridden.data_dir == override_data
    assert overridden.port == 9001
    assert "data_dir" in overridden.env_overrides
    assert "port" in overridden.env_overrides


def test_hardware_auto_profiler(tmp_path: Path) -> None:
    profile = detect_hardware_profile(cache_dir=tmp_path)
    assert profile.cpu_cores >= 1
    assert profile.ram_gib > 0.0
    assert profile.disk_free_gib >= 0.0
    assert profile.recommended_proxy_cache_gib >= 4
    assert set(profile.recommended_lanes.keys()) == {
        "ui_urgent",
        "ingest_fast",
        "thumbs",
        "face_cpu",
        "vlm_local",
        "cloud_optin",
    }
    assert profile.recommended_lanes["vlm_local"] == 1
