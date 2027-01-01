"""Localhost security middleware: Host allowlist, Origin/Sec-Fetch-Site checks, CSRF, and bind guard."""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
from collections.abc import Iterable
from http.cookies import SimpleCookie
from urllib.parse import urlparse

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mirrormere import auth as auth_core

CSRF_HEADER = "X-Mirrormere-CSRF"
_CSRF_HEADER_BYTES = CSRF_HEADER.lower().encode("ascii")

MUTATING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
TEST_HOSTNAMES = frozenset({"testserver"})
ALLOWED_SEC_FETCH_SITES = frozenset({"same-origin", "none"})
_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_PUBLIC_AUTH_PATHS = frozenset(
    {
        "/api/healthz",
        "/api/theme",
        "/api/auth/status",
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/mfa/verify",
        "/api/auth/passkey/login/options",
        "/api/auth/passkey/login/verify",
    }
)

_READ_ONLY_ALLOWED_MUTATION_PATHS = frozenset(
    {
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/mfa/verify",
        "/api/auth/passkey/login/options",
        "/api/auth/passkey/login/verify",
        "/api/search",
        "/api/geo/recommendations",
        "/api/geo/date-suggestions",
    }
)


def generate_csrf_token() -> str:
    """Generate a cryptographically random per-session CSRF token."""
    return secrets.token_urlsafe(32)


def is_loopback_host(host: str) -> bool:
    """Return True if host refers strictly to a loopback interface."""
    cleaned = host.strip().lower().strip("[]")
    if cleaned in LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def is_tailscale_host(host: str) -> bool:
    """Return True if host is a private Tailscale MagicDNS (*.ts.net) or CGNAT (100.64.0.0/10) host."""
    cleaned = host.strip().lower().strip("[]").rstrip(".")
    if cleaned.endswith(".ts.net") and len(cleaned) > len(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
        return isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT_NET
    except ValueError:
        return False


def validate_bind_host(
    host: str,
    *,
    allow_remote: bool = False,
    bearer_token: str | None = None,
) -> None:
    """Enforce strict loopback bind unless explicit remote opt-in + bearer token are configured."""
    if is_loopback_host(host):
        return
    if not allow_remote:
        raise ValueError(
            f"Refusing to bind to non-loopback host {host!r} without explicit remote opt-in. "
            "Use 127.0.0.1 or pass --allow-remote with a non-empty bearer token."
        )
    if not bearer_token or len(bearer_token.strip()) < 16:
        raise ValueError(
            f"Refusing to bind to non-loopback host {host!r}: "
            "remote mode requires a bearer token of at least 16 characters."
        )


def _parse_host_header(raw_host: str) -> tuple[str, int | None] | None:
    """Parse an HTTP Host header into (lowercase_hostname, optional_port), or None if malformed."""
    value = raw_host.strip()
    if not value or any(ch in value for ch in ("/", "\\", "@", " ", "\t", "\r", "\n")):
        return None

    # Bracketed IPv6 literal, e.g. [::1] or [::1]:8742
    if value.startswith("["):
        end_bracket = value.find("]")
        if end_bracket == -1:
            return None
        hostname = value[1:end_bracket].lower()
        rest = value[end_bracket + 1 :]
        if not rest:
            return hostname, None
        if not rest.startswith(":"):
            return None
        port_str = rest[1:]
        if not port_str.isdigit():
            return None
        port = int(port_str)
        return (hostname, port) if 1 <= port <= 65535 else None

    # Regular hostname or IPv4, with optional :port
    if ":" in value:
        parts = value.rsplit(":", 1)
        if ":" in parts[0]:
            # Unbracketed IPv6 without port
            return value.lower(), None
        hostname, port_str = parts[0].lower(), parts[1]
        if not hostname or not port_str.isdigit():
            return None
        port = int(port_str)
        return (hostname, port) if 1 <= port <= 65535 else None

    return value.lower(), None


def _is_public_share_path(path: str) -> bool:
    """Return True for public shared album routes (/s/{token}*) which use their own token/password/cookie security."""
    return path == "/s" or path.startswith("/s/")


def _host_is_allowed(
    hostname: str,
    port: int | None,
    *,
    allowed_hostnames: frozenset[str],
    allowed_ports: frozenset[int] | None,
) -> bool:
    if hostname not in allowed_hostnames:
        return False
    if hostname in TEST_HOSTNAMES:
        return True
    if not is_loopback_host(hostname) and port in (None, 80, 443):
        return True
    return not (allowed_ports is not None and port is not None and port not in allowed_ports)


def _extract_cookie(headers: dict[bytes, bytes], name: str) -> str | None:
    raw = headers.get(b"cookie")
    if not raw:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw.decode("latin-1"))
    except Exception:
        return None
    morsel = jar.get(name)
    return morsel.value if morsel is not None else None


def _extract_client_ip(headers: dict[bytes, bytes], scope: Scope) -> str:
    cf_ip = headers.get(b"cf-connecting-ip")
    if cf_ip:
        return cf_ip.decode("latin-1").strip()
    xff = headers.get(b"x-forwarded-for")
    if xff:
        return xff.decode("latin-1").split(",")[0].strip()
    client = scope.get("client")
    if client and len(client) >= 1:
        return str(client[0])
    return "127.0.0.1"


_DEFAULT_CSP = (
    b"default-src 'self'; "
    b"script-src 'self' 'unsafe-inline'; "
    b"style-src 'self' 'unsafe-inline'; "
    b"img-src 'self' data: blob: https://*.tile.openstreetmap.org https://server.arcgisonline.com https://*.basemaps.cartocdn.com; "
    b"font-src 'self' data:; "
    b"connect-src 'self'; "
    b"media-src 'self' blob:; "
    b"frame-ancestors 'none'; "
    b"base-uri 'self'; "
    b"form-action 'self'"
)


async def _send_json_error(
    send: Send,
    status_code: int,
    detail: str,
    *,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    resp_headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    if extra_headers:
        resp_headers.extend(extra_headers)
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": resp_headers,
        }
    )
    await send({"type": "http.response.body", "body": body})


class LocalhostSecurityMiddleware:
    """Pure ASGI middleware enforcing anti-DNS-rebinding Host checks, Origin/Sec-Fetch-Site, and CSRF."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        csrf_token: str,
        allowed_ports: Iterable[int] | None = None,
        extra_allowed_hosts: Iterable[str] = (),
        allow_test_hosts: bool = True,
        bearer_token: str | None = None,
        db: object | None = None,
        read_only_mode: bool = False,
    ) -> None:
        self.app = app
        self.csrf_token = csrf_token
        self.allowed_ports = frozenset(int(p) for p in allowed_ports) if allowed_ports is not None else None
        hostnames = set(LOOPBACK_HOSTNAMES)
        if allow_test_hosts:
            hostnames.update(TEST_HOSTNAMES)
        for h in extra_allowed_hosts:
            cleaned = h.strip().lower().strip("[]")
            if cleaned:
                hostnames.add(cleaned)
        self.allowed_hostnames = frozenset(hostnames)
        self.bearer_token = bearer_token.strip() if bearer_token else None
        self.db = db
        self.read_only_mode = read_only_mode

    def _authenticate_request(self, headers: dict[bytes, bytes], scope: Scope) -> str | None:
        """Return auth method ('bearer_token' | 'static_bearer' | 'session') or None."""
        auth_raw = headers.get(b"authorization", b"").decode("latin-1").strip()
        if auth_raw:
            parts = auth_raw.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                raw_bearer = parts[1].strip()
                if self.bearer_token is not None and hmac.compare_digest(raw_bearer, self.bearer_token):
                    return "static_bearer"
                if self.db is not None:
                    principal = auth_core.verify_api_bearer_token(
                        self.db,  # type: ignore[arg-type]
                        raw_bearer,
                        client_ip=_extract_client_ip(headers, scope),
                        read_only_db=self.read_only_mode,
                    )
                    if principal is not None:
                        return "bearer_token"

        if self.db is not None:
            sess_cookie = _extract_cookie(headers, auth_core.SESSION_COOKIE_NAME)
            if sess_cookie:
                principal = auth_core.verify_session_token(
                    self.db,  # type: ignore[arg-type]
                    sess_cookie,
                    require_mfa_verified=True,
                )
                if principal is not None:
                    return "session"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))

        # 1. Anti-DNS-rebinding Host header check
        raw_host_bytes = headers.get(b"host")
        if not raw_host_bytes:
            await _send_json_error(send, 403, "Missing Host header")
            return
        parsed_host = _parse_host_header(raw_host_bytes.decode("latin-1"))
        if parsed_host is None or not _host_is_allowed(
            parsed_host[0],
            parsed_host[1],
            allowed_hostnames=self.allowed_hostnames,
            allowed_ports=self.allowed_ports,
        ):
            await _send_json_error(send, 403, "Forbidden Host header")
            return

        hostname = parsed_host[0]
        is_public_share = _is_public_share_path(path)
        is_protected_surface = (
            path == "/api"
            or path.startswith("/api/")
            or path == "/media"
            or path.startswith("/media/")
        )
        is_edge_proxy = headers.get(b"x-mirrormere-edge", b"").decode("latin-1").strip() == "1"
        is_remote = is_edge_proxy or (
            not is_loopback_host(hostname) and hostname not in TEST_HOSTNAMES
        )

        auth_method: str | None = None

        # 2. Authentication gate:
        #    - Always enforced on remote hosts (e.g. mirrormere.app / Tailscale) via session cookie
        #      (Passkey / Password+TOTP MFA) OR revocable per-device Bearer token.
        #    - Also enforced whenever legacy static --bearer-token is configured.
        #    - Public share routes (/s/*) and public auth/health routes remain reachable as designed.
        if (
            not is_public_share
            and is_protected_surface
            and path not in _PUBLIC_AUTH_PATHS
            and (is_remote or self.bearer_token is not None)
        ):
            auth_method = self._authenticate_request(headers, scope)
            if auth_method is None:
                await _send_json_error(
                    send,
                    401,
                    "Authentication required",
                    extra_headers=[(b"www-authenticate", b'Bearer realm="Mirrormere"')],
                )
                return

        # 3. Never expose raw host filesystem directory browser over public/edge remote access.
        #    Allow read-only GET /api/fs/browse strictly for authenticated direct Tailscale
        #    admin sessions (so headless homelab libraries/inboxes can be configured remotely).
        if is_remote and (path == "/api/fs" or path.startswith("/api/fs/")):
            allow_tailscale_browse = (
                method == "GET"
                and path == "/api/fs/browse"
                and auth_method is not None
                and not is_edge_proxy
                and not self.read_only_mode
                and is_tailscale_host(hostname)
            )
            if not allow_tailscale_browse:
                await _send_json_error(
                    send, 403, "Local filesystem browsing is disabled over remote access"
                )
                return

        # 4. Read-only standby replica guard (used on OCI standby when home PC is asleep)
        if (
            self.read_only_mode
            and method in MUTATING_METHODS
            and not is_public_share
            and path not in _READ_ONLY_ALLOWED_MUTATION_PATHS
        ):
            body = json.dumps(
                {
                    "detail": "Home PC is offline — Mirrormere is currently in read-only standby mode.",
                    "read_only": True,
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        # 5. Mutating request checks: Sec-Fetch-Site, Origin, and CSRF token
        #    Per-device API bearer tokens (`mmt_*`, auth_method == 'bearer_token') are immune to browser CSRF;
        #    legacy static `--bearer-token` keeps CSRF enforcement for existing companion web clients.
        if method in MUTATING_METHODS and not is_public_share:
            if auth_method is None and headers.get(b"authorization"):
                auth_method = self._authenticate_request(headers, scope)
            is_device_api_token = auth_method == "bearer_token"

            if not is_device_api_token:
                sec_fetch_site = headers.get(b"sec-fetch-site")
                if sec_fetch_site is not None:
                    sfs_val = sec_fetch_site.decode("latin-1").strip().lower()
                    if sfs_val not in ALLOWED_SEC_FETCH_SITES:
                        await _send_json_error(send, 403, f"Cross-site request blocked ({sfs_val})")
                        return

                origin_bytes = headers.get(b"origin")
                if origin_bytes is not None:
                    origin_val = origin_bytes.decode("latin-1").strip()
                    if not origin_val or origin_val.lower() == "null":
                        await _send_json_error(send, 403, "Forbidden Origin header")
                        return
                    parsed_origin = urlparse(origin_val)
                    origin_host = (parsed_origin.hostname or "").lower()
                    if (
                        parsed_origin.scheme not in ("http", "https")
                        or not _host_is_allowed(
                            origin_host,
                            parsed_origin.port,
                            allowed_hostnames=self.allowed_hostnames,
                            allowed_ports=self.allowed_ports,
                        )
                    ):
                        await _send_json_error(send, 403, "Forbidden Origin header")
                        return

                if path.startswith("/api/"):
                    provided_csrf = headers.get(_CSRF_HEADER_BYTES, b"").decode("latin-1").strip()
                    if not provided_csrf or not hmac.compare_digest(provided_csrf, self.csrf_token):
                        await _send_json_error(send, 403, "Invalid or missing CSRF token")
                        return

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                resp_headers: list[tuple[bytes, bytes]] = list(message.get("headers", []))
                existing_names = {k.lower() for k, _ in resp_headers}
                if b"x-content-type-options" not in existing_names:
                    resp_headers.append((b"x-content-type-options", b"nosniff"))
                if b"x-frame-options" not in existing_names:
                    resp_headers.append((b"x-frame-options", b"DENY"))
                if b"referrer-policy" not in existing_names:
                    resp_headers.append((b"referrer-policy", b"same-origin"))
                if b"permissions-policy" not in existing_names:
                    resp_headers.append((b"permissions-policy", b"camera=(), microphone=(), geolocation=()"))
                if b"content-security-policy" not in existing_names:
                    resp_headers.append((b"content-security-policy", _DEFAULT_CSP))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)
