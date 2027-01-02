"""Write-only secret storage using OS keyring with strict 0600 local fallback."""

from __future__ import annotations

import contextlib
import json
import os
import secrets as _stdlib_secrets
import stat
import tempfile
from pathlib import Path

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from mirrormere.config import APP_SLUG, load_bootstrap_config
from mirrormere.models import SecretStatus

KEYRING_SERVICE = APP_SLUG
GEMINI_API_KEY_NAME = "gemini_api_key"
OPENAI_COMPAT_API_KEY_NAME = "openai_compat_api_key"
ANTHROPIC_API_KEY_NAME = "anthropic_api_key"
TAILSCALE_AUTH_TOKEN_NAME = "tailscale_bearer_token"
TOTP_ENCRYPTION_KEY_NAME = "totp_encryption_key"

# Secrets required to survive headless systemd reboots when OS desktop keyring is locked/unavailable
_HEADLESS_RESILIENT_SECRETS = frozenset(
    {
        TOTP_ENCRYPTION_KEY_NAME,
        TAILSCALE_AUTH_TOKEN_NAME,
    }
)


def _is_headless_fallback_enabled() -> bool:
    """Return True when MIRRORMERE_HEADLESS_FALLBACK=1 keeps a 0600 secrets.json mirror alongside keyring."""
    return os.environ.get("MIRRORMERE_HEADLESS_FALLBACK", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def mask_secret_hint(value: str | None) -> str | None:
    """Return a non-reversible masked hint (e.g. '...a1b2') without leaking plaintext."""
    if not value:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) >= 4:
        return f"...{stripped[-4:]}"
    return "..."


def _fallback_path(data_dir: Path | None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "secrets.json"
    return load_bootstrap_config().secrets_fallback_path


def _read_fallback_store(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def _write_fallback_store(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")

    # Create temp file in same directory with strict 0600 permissions before writing secret bytes.
    fd, tmp_name = tempfile.mkstemp(prefix=".secrets.", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(tmp_name, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp_name, path)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def set_secret(
    name: str,
    value: str,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> SecretStatus:
    """Store a secret in OS keyring, falling back cleanly to 0600 DATA_DIR/secrets.json."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Secret value must not be empty")

    stored_in_keyring = False
    if use_keyring:
        try:
            keyring.set_password(KEYRING_SERVICE, name, cleaned)
            stored_in_keyring = True
        except (KeyringError, RuntimeError, OSError, TimeoutError):
            stored_in_keyring = False

    fb_path = _fallback_path(data_dir)
    keep_fallback_backup = _is_headless_fallback_enabled() or (name in _HEADLESS_RESILIENT_SECRETS)
    if stored_in_keyring and not keep_fallback_backup:
        # Remove any stale fallback copy so only one source holds the secret.
        if fb_path.is_file():
            store = _read_fallback_store(fb_path)
            if name in store:
                del store[name]
                _write_fallback_store(fb_path, store)
    else:
        store = _read_fallback_store(fb_path)
        store[name] = cleaned
        _write_fallback_store(fb_path, store)

    return SecretStatus(configured=True, hint=mask_secret_hint(cleaned))


def get_secret(
    name: str,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> str | None:
    """Retrieve plaintext secret for internal backend/worker use only (never expose to API)."""
    if use_keyring:
        try:
            val = keyring.get_password(KEYRING_SERVICE, name)
            if val:
                return val
        except (KeyringError, RuntimeError, OSError, TimeoutError):
            pass

    store = _read_fallback_store(_fallback_path(data_dir))
    val = store.get(name)
    return val if val else None


def delete_secret(
    name: str,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> SecretStatus:
    """Delete a secret from both OS keyring and local fallback store."""
    if use_keyring:
        with contextlib.suppress(PasswordDeleteError, KeyringError, RuntimeError, OSError):
            keyring.delete_password(KEYRING_SERVICE, name)

    fb_path = _fallback_path(data_dir)
    if fb_path.is_file():
        store = _read_fallback_store(fb_path)
        if name in store:
            del store[name]
            _write_fallback_store(fb_path, store)

    return SecretStatus(configured=False, hint=None)


def get_secret_status(
    name: str,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> SecretStatus:
    """Return write-only status {configured, hint} without ever exposing the raw secret."""
    val = get_secret(name, data_dir=data_dir, use_keyring=use_keyring)
    if not val:
        return SecretStatus(configured=False, hint=None)
    return SecretStatus(configured=True, hint=mask_secret_hint(val))


def ensure_or_rotate_bearer_token(
    *,
    rotate: bool = False,
    data_dir: Path | None = None,
    use_keyring: bool = True,
) -> str:
    """Return existing Tailscale bearer token or generate & persist a fresh URL-safe 256-bit token."""
    if not rotate:
        existing = get_secret(
            TAILSCALE_AUTH_TOKEN_NAME,
            data_dir=data_dir,
            use_keyring=use_keyring,
        )
        if existing:
            return existing

    token = _stdlib_secrets.token_urlsafe(32)
    set_secret(
        TAILSCALE_AUTH_TOKEN_NAME,
        token,
        data_dir=data_dir,
        use_keyring=use_keyring,
    )
    return token
