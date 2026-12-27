"""Authentication, Passkeys (WebAuthn), TOTP MFA, Multi-User & Device Token routes."""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from mirrormere import auth as auth_core
from mirrormere.api.security import is_loopback_host
from mirrormere.db.connection import Database

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _get_rate_limiter(request: Request) -> auth_core.AuthRateLimiter:
    limiter = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is None:
        limiter = auth_core.AuthRateLimiter()
        request.app.state.auth_rate_limiter = limiter
    return limiter


def _get_challenge_store(request: Request) -> auth_core.WebAuthnChallengeStore:
    store = getattr(request.app.state, "webauthn_challenges", None)
    if store is None:
        store = auth_core.WebAuthnChallengeStore()
        request.app.state.webauthn_challenges = store
    return store


def _client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "127.0.0.1"


def _is_remote_request(request: Request) -> bool:
    if request.headers.get("x-mirrormere-edge") == "1":
        return True
    raw_host = request.headers.get("host", "127.0.0.1").split(":", 1)[0].strip().lower()
    return not is_loopback_host(raw_host) and raw_host != "testserver"


def _is_https_request(request: Request) -> bool:
    xfp = request.headers.get("x-forwarded-proto", "").lower()
    if xfp == "https":
        return True
    return request.url.scheme == "https"


def _resolve_rp_and_origins(request: Request) -> tuple[str, list[str]]:
    raw_host = request.headers.get("host", "localhost").strip()
    hostname = raw_host.split(":", 1)[0].lower()
    env_rp = os.environ.get("MIRRORMERE_RP_ID", "").strip().lower()
    if hostname in ("127.0.0.1", "localhost", "::1"):
        rp_id = "localhost"
    elif env_rp and (hostname == env_rp or hostname.endswith("." + env_rp)):
        rp_id = env_rp
    else:
        rp_id = hostname

    scheme = "https" if _is_https_request(request) else "http"
    origins = [f"{scheme}://{raw_host}"]
    if hostname == "127.0.0.1" and ":" in raw_host:
        port = raw_host.split(":", 1)[1]
        origins.append(f"{scheme}://localhost:{port}")
    elif hostname == "localhost" and ":" in raw_host:
        port = raw_host.split(":", 1)[1]
        origins.append(f"{scheme}://127.0.0.1:{port}")
    if env_rp:
        origins.append(f"https://{env_rp}")
        origins.append(f"https://www.{env_rp}")
    # Preserve order, deduplicate
    seen: set[str] = set()
    uniq: list[str] = []
    for orig in origins:
        if orig not in seen:
            seen.add(orig)
            uniq.append(orig)
    return rp_id, uniq


def _set_session_cookie(response: Response, request: Request, raw_token: str) -> None:
    response.set_cookie(
        key=auth_core.SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=auth_core.SESSION_TTL_DAYS * 86400,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        path="/",
    )


def _set_mfa_cookie(response: Response, request: Request, raw_token: str) -> None:
    response.set_cookie(
        key=auth_core.MFA_COOKIE_NAME,
        value=raw_token,
        max_age=auth_core.MFA_PENDING_TTL_MINUTES * 60,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        path="/",
    )


def _resolve_active_user(request: Request) -> auth_core.AuthenticatedPrincipal | None:
    db: Database = request.app.state.db
    # 1. Session cookie
    sess_cookie = request.cookies.get(auth_core.SESSION_COOKIE_NAME)
    if sess_cookie:
        principal = auth_core.verify_session_token(db, sess_cookie, require_mfa_verified=True)
        if principal is not None:
            return principal

    # 2. Bearer token
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        raw_bearer = auth_header[7:].strip()
        principal = auth_core.verify_api_bearer_token(
            db,
            raw_bearer,
            client_ip=_client_ip(request),
            read_only_db=bool(getattr(request.app.state, "read_only_mode", False)),
        )
        if principal is not None:
            return principal

    # 3. Local loopback auto-admin (when at least one admin user exists, map to first admin)
    if not _is_remote_request(request):
        with db.read_conn() as conn:
            try:
                row = conn.execute(
                    """
                    SELECT id, username, display_name, role
                    FROM auth_users
                    WHERE disabled = 0
                    ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, id ASC
                    LIMIT 1
                    """
                ).fetchone()
            except Exception:
                row = None
        if row is not None:
            return auth_core.AuthenticatedPrincipal(
                user_id=int(row["id"]),
                username=str(row["username"]),
                display_name=str(row["display_name"]),
                role=str(row["role"]),
                auth_method="local",
            )
    return None


def _require_user(request: Request) -> auth_core.AuthenticatedPrincipal:
    principal = _resolve_active_user(request)
    if principal is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return principal


def _require_admin(request: Request) -> auth_core.AuthenticatedPrincipal:
    principal = _require_user(request)
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="Admin role required.")
    return principal


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=48)
    display_name: str = Field("", max_length=80)
    password: str = Field(..., min_length=auth_core.MIN_PASSWORD_LEN, max_length=200)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1, max_length=200)


class MfaVerifyRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=32)


class MfaDisableRequest(BaseModel):
    password: str | None = None
    code: str | None = None


class PasskeyRegisterVerifyRequest(BaseModel):
    challenge_id: str
    credential: dict[str, Any]
    label: str = Field("Passkey", max_length=80)


class PasskeyLoginOptionsRequest(BaseModel):
    username: str | None = None


class PasskeyLoginVerifyRequest(BaseModel):
    challenge_id: str
    credential: dict[str, Any]


class CreateTokenRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    scopes: str = Field("full")


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=48)
    display_name: str = Field("", max_length=80)
    password: str = Field(..., min_length=auth_core.MIN_PASSWORD_LEN, max_length=200)
    role: str = Field("member")


@router.get("/status")
def auth_status_endpoint(request: Request) -> dict[str, Any]:
    """Always reachable: tells the SPA whether login/MFA/setup is needed."""
    db: Database = request.app.state.db
    is_remote = _is_remote_request(request)
    read_only = bool(getattr(request.app.state, "read_only_mode", False))
    user_count = auth_core.count_users(db)
    setup_required = user_count == 0
    passkeys_available = auth_core.count_passkeys(db) > 0

    principal = _resolve_active_user(request)
    authenticated = (not is_remote) or (principal is not None)

    mfa_pending = False
    if not authenticated:
        mfa_cookie = request.cookies.get(auth_core.MFA_COOKIE_NAME)
        if mfa_cookie:
            pending_principal = auth_core.verify_session_token(
                db, mfa_cookie, require_mfa_verified=False
            )
            mfa_pending = pending_principal is not None

    user_info: dict[str, Any] | None = None
    if principal is not None:
        with db.read_conn() as conn:
            try:
                user_info = auth_core.get_user_summary(conn, principal.user_id)
            except Exception:
                user_info = None

    public_origin = os.environ.get("MIRRORMERE_PUBLIC_ORIGIN", "").strip() or (
        f"{'https' if _is_https_request(request) else 'http'}://{request.headers.get('host', '127.0.0.1:8742')}"
    )

    return {
        "is_remote": is_remote,
        "read_only": read_only,
        "setup_required": setup_required,
        "authenticated": authenticated,
        "mfa_pending": mfa_pending,
        "passkeys_available": passkeys_available,
        "user": user_info,
        "auth_method": principal.auth_method if principal else None,
        "csrf_token": request.app.state.csrf_token,
        "public_origin": public_origin,
    }


@router.post("/setup")
def auth_setup_endpoint(
    payload: SetupRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Create the initial Admin account when no users exist yet."""
    if bool(getattr(request.app.state, "read_only_mode", False)):
        raise HTTPException(status_code=503, detail="Cannot initialize accounts in read-only standby mode.")
    db: Database = request.app.state.db
    if auth_core.count_users(db) > 0:
        raise HTTPException(status_code=409, detail="Initial admin account has already been created.")
    try:
        user = auth_core.create_user(
            db,
            username=payload.username,
            display_name=payload.display_name or payload.username,
            password=payload.password,
            role="admin",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_sess, _ = auth_core.create_session(
        db,
        user_id=user["id"],
        mfa_verified=True,
        user_agent=request.headers.get("user-agent", ""),
        created_ip=_client_ip(request),
    )
    _set_session_cookie(response, request, raw_sess)
    return {"user": user, "authenticated": True}


@router.post("/login")
def auth_login_endpoint(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Authenticate with username + password; triggers MFA step if TOTP is enabled."""
    ip = _client_ip(request)
    allowed, retry = _get_rate_limiter(request).check_and_record(f"login:{ip}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many sign-in attempts. Try again in {retry} seconds.",
        )

    db: Database = request.app.state.db
    user = auth_core.authenticate_password(db, payload.username, payload.password)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    _get_rate_limiter(request).reset(f"login:{ip}")
    read_only = bool(getattr(request.app.state, "read_only_mode", False))

    if user["totp_enabled"]:
        if read_only:
            # Stateless fallback not needed when home is online; standby can still use local session DB if writable
            pass
        raw_mfa, _ = auth_core.create_session(
            db,
            user_id=user["id"],
            mfa_verified=False,
            user_agent=request.headers.get("user-agent", ""),
            created_ip=ip,
            ttl_minutes=auth_core.MFA_PENDING_TTL_MINUTES,
        )
        _set_mfa_cookie(response, request, raw_mfa)
        return {"authenticated": False, "mfa_required": True, "username": user["username"]}

    raw_sess, _ = auth_core.create_session(
        db,
        user_id=user["id"],
        mfa_verified=True,
        user_agent=request.headers.get("user-agent", ""),
        created_ip=ip,
    )
    _set_session_cookie(response, request, raw_sess)
    return {"authenticated": True, "mfa_required": False, "user": user}


@router.post("/mfa/verify")
def auth_mfa_verify_endpoint(
    payload: MfaVerifyRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Complete second-factor TOTP (or single-use recovery code) verification."""
    ip = _client_ip(request)
    allowed, retry = _get_rate_limiter(request).check_and_record(f"mfa:{ip}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many MFA attempts. Try again in {retry} seconds.",
        )

    db: Database = request.app.state.db
    mfa_cookie = request.cookies.get(auth_core.MFA_COOKIE_NAME)
    pending = auth_core.verify_session_token(db, mfa_cookie, require_mfa_verified=False)
    if pending is None:
        raise HTTPException(status_code=401, detail="MFA session expired. Please sign in again.")

    if not auth_core.verify_totp_or_recovery(db, pending.user_id, payload.code):
        raise HTTPException(status_code=401, detail="Invalid authenticator or recovery code.")

    _get_rate_limiter(request).reset(f"mfa:{ip}")
    auth_core.revoke_session_token(db, mfa_cookie)
    raw_sess, _ = auth_core.create_session(
        db,
        user_id=pending.user_id,
        mfa_verified=True,
        user_agent=request.headers.get("user-agent", ""),
        created_ip=ip,
    )
    response.delete_cookie(auth_core.MFA_COOKIE_NAME, path="/")
    _set_session_cookie(response, request, raw_sess)
    with db.read_conn() as conn:
        user_info = auth_core.get_user_summary(conn, pending.user_id)
    return {"authenticated": True, "user": user_info}


@router.post("/logout")
def auth_logout_endpoint(request: Request, response: Response) -> dict[str, Any]:
    db: Database = request.app.state.db
    sess = request.cookies.get(auth_core.SESSION_COOKIE_NAME)
    mfa = request.cookies.get(auth_core.MFA_COOKIE_NAME)
    if sess:
        auth_core.revoke_session_token(db, sess)
    if mfa:
        auth_core.revoke_session_token(db, mfa)
    response.delete_cookie(auth_core.SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(auth_core.MFA_COOKIE_NAME, path="/")
    return {"ok": True}


# ---------------------------------------------------------------------------
# TOTP MFA Enrollment & Management
# ---------------------------------------------------------------------------

@router.post("/mfa/enroll/start")
def mfa_enroll_start_endpoint(request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    return auth_core.start_totp_enrollment(db, principal.user_id, issuer="Mirrormere")


@router.post("/mfa/enroll/confirm")
def mfa_enroll_confirm_endpoint(payload: MfaVerifyRequest, request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    try:
        recovery_codes = auth_core.confirm_totp_enrollment(db, principal.user_id, payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"totp_enabled": True, "recovery_codes": recovery_codes}


@router.post("/mfa/disable")
def mfa_disable_endpoint(payload: MfaDisableRequest, request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    try:
        auth_core.disable_totp(db, principal.user_id, password=payload.password, code=payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"totp_enabled": False}


# ---------------------------------------------------------------------------
# Passkeys (WebAuthn / FIDO2)
# ---------------------------------------------------------------------------

@router.get("/passkeys")
def list_passkeys_endpoint(request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    return {"items": auth_core.list_passkeys(db, principal.user_id)}


@router.post("/passkey/register/options")
def passkey_register_options_endpoint(request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    rp_id, _ = _resolve_rp_and_origins(request)
    challenge_id, options = auth_core.begin_passkey_registration(
        db,
        _get_challenge_store(request),
        user_id=principal.user_id,
        rp_id=rp_id,
    )
    return {"challenge_id": challenge_id, "options": options}


@router.post("/passkey/register/verify")
def passkey_register_verify_endpoint(
    payload: PasskeyRegisterVerifyRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    _, origins = _resolve_rp_and_origins(request)
    try:
        pk = auth_core.finish_passkey_registration(
            db,
            _get_challenge_store(request),
            challenge_id=payload.challenge_id,
            user_id=principal.user_id,
            credential=payload.credential,
            expected_origins=origins,
            label=payload.label,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Passkey registration failed: {exc}") from exc
    return {"passkey": pk}


@router.delete("/passkeys/{passkey_id}")
def delete_passkey_endpoint(passkey_id: int, request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    deleted = auth_core.delete_passkey(db, passkey_id=passkey_id, user_id=principal.user_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Passkey not found.")
    return {"deleted": True}


@router.post("/passkey/login/options")
def passkey_login_options_endpoint(
    payload: PasskeyLoginOptionsRequest,
    request: Request,
) -> dict[str, Any]:
    db: Database = request.app.state.db
    rp_id, _ = _resolve_rp_and_origins(request)
    challenge_id, options = auth_core.begin_passkey_authentication(
        db,
        _get_challenge_store(request),
        rp_id=rp_id,
        username=payload.username,
    )
    return {"challenge_id": challenge_id, "options": options}


@router.post("/passkey/login/verify")
def passkey_login_verify_endpoint(
    payload: PasskeyLoginVerifyRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    ip = _client_ip(request)
    allowed, retry = _get_rate_limiter(request).check_and_record(f"passkey:{ip}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many passkey attempts. Try again in {retry} seconds.",
        )

    db: Database = request.app.state.db
    _, origins = _resolve_rp_and_origins(request)
    try:
        user = auth_core.finish_passkey_authentication(
            db,
            _get_challenge_store(request),
            challenge_id=payload.challenge_id,
            credential=payload.credential,
            expected_origins=origins,
            read_only_db=bool(getattr(request.app.state, "read_only_mode", False)),
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"Passkey verification failed: {exc}") from exc

    _get_rate_limiter(request).reset(f"passkey:{ip}")
    raw_sess, _ = auth_core.create_session(
        db,
        user_id=user["id"],
        mfa_verified=True,
        user_agent=request.headers.get("user-agent", ""),
        created_ip=ip,
    )
    _set_session_cookie(response, request, raw_sess)
    return {"authenticated": True, "user": user}


# ---------------------------------------------------------------------------
# Per-Device API Tokens (Native Android App / CLI)
# ---------------------------------------------------------------------------

@router.get("/tokens")
def list_tokens_endpoint(request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    return {"items": auth_core.list_api_tokens(db, principal.user_id)}


@router.post("/tokens")
def create_token_endpoint(payload: CreateTokenRequest, request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    try:
        tok = auth_core.create_api_token(
            db,
            user_id=principal.user_id,
            name=payload.name,
            scopes=payload.scopes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return tok


@router.delete("/tokens/{token_id}")
def revoke_token_endpoint(token_id: int, request: Request) -> dict[str, Any]:
    principal = _require_user(request)
    db: Database = request.app.state.db
    ok = auth_core.revoke_api_token(
        db,
        token_id=token_id,
        user_id=principal.user_id,
        is_admin=principal.role == "admin",
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Device token not found.")
    return {"revoked": True}


# ---------------------------------------------------------------------------
# Multi-User Management (Admin only — e.g. invite Emily)
# ---------------------------------------------------------------------------

@router.get("/users")
def list_users_endpoint(request: Request) -> dict[str, Any]:
    _require_admin(request)
    db: Database = request.app.state.db
    return {"items": auth_core.list_users(db)}


@router.post("/users")
def create_user_endpoint(payload: CreateUserRequest, request: Request) -> dict[str, Any]:
    _require_admin(request)
    db: Database = request.app.state.db
    try:
        user = auth_core.create_user(
            db,
            username=payload.username,
            display_name=payload.display_name or payload.username,
            password=payload.password,
            role=payload.role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": user}


@router.delete("/users/{user_id}")
def delete_user_endpoint(user_id: int, request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    if principal.user_id == user_id:
        raise HTTPException(status_code=400, detail="Cannot delete your own active account.")
    db: Database = request.app.state.db
    try:
        deleted = auth_core.delete_user(db, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="User not found.")
    return {"deleted": True}
