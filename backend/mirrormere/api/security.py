"""Localhost security middleware: Host allowlist, TCP peer loopback checks, scopes/roles, Origin/Sec-Fetch-Site, CSRF, and bind guard."""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import re
import secrets
from collections.abc import Iterable
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mirrormere import auth as auth_core

CSRF_HEADER = "X-Mirrormere-CSRF"
_CSRF_HEADER_BYTES = CSRF_HEADER.lower().encode("ascii")

MUTATING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
TEST_HOSTNAMES = frozenset({"testserver"})
ALLOWED_SEC_FETCH_SITES = frozenset({"same-origin", "none"})
_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_DEFAULT_TRUSTED_PROXY_NETWORKS: tuple[
    ipaddress.IPv4Network | ipaddress.IPv6Network, ...
] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("172.16.0.0/12"),
)

_PUBLIC_AUTH_PATHS = frozenset(
    {
        "/api/healthz",
        "/api/theme",
        "/api/public/beacon",
        "/api/auth/status",
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/mfa/verify",
        "/api/auth/passkey/login/options",
        "/api/auth/passkey/login/verify",
    }
)

_READ_ONLY_QUERY_POST_PATHS = frozenset(
    {
        "/api/search",
        "/api/geo/recommendations",
        "/api/geo/date-suggestions",
    }
)

_READ_ONLY_ALLOWED_MUTATION_PATHS = frozenset(
    {
        "/api/public/beacon",
        "/api/analytics/event",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/mfa/verify",
        "/api/auth/passkey/login/options",
        "/api/auth/passkey/login/verify",
        *_READ_ONLY_QUERY_POST_PATHS,
    }
)

_ASSET_DELETE_PATH_RE = re.compile(r"^/api/assets/\d+/delete$")
_MAX_INSPECT_BODY_BYTES = 65_536


def generate_csrf_token() -> str:
    """Generate a cryptographically random per-session CSRF token."""
    return secrets.token_urlsafe(32)


def _parse_ip(raw: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IPv4/IPv6 string (unwrapping brackets, zone IDs, and IPv4-mapped IPv6)."""
    if not raw:
        return None
    cleaned = raw.strip().strip("[]")
    if not cleaned:
        return None
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        return addr
    except ValueError:
        return None


def is_loopback_peer(peer_ip: str | None) -> bool:
    """Return True strictly if TCP peer socket IP is a real loopback address (127.0.0.0/8 or ::1)."""
    addr = _parse_ip(peer_ip)
    return addr is not None and addr.is_loopback


def _get_trusted_proxy_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Return loopback + Docker bridge + MIRRORMERE_TRUSTED_PROXIES CIDRs."""
    extra_raw = os.environ.get("MIRRORMERE_TRUSTED_PROXIES", "").strip()
    if not extra_raw:
        return _DEFAULT_TRUSTED_PROXY_NETWORKS
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = list(
        _DEFAULT_TRUSTED_PROXY_NETWORKS
    )
    for token in extra_raw.split(","):
        entry = token.strip()
        if not entry:
            continue
        try:
            nets.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    return tuple(nets)


def is_trusted_proxy_peer(peer_ip: str | None) -> bool:
    """Return True only if actual TCP peer socket IP is loopback or a configured trusted proxy."""
    addr = _parse_ip(peer_ip)
    if addr is None:
        return False
    return any(addr in net for net in _get_trusted_proxy_networks())


def is_loopback_host(host: str) -> bool:
    """Return True if host refers strictly to a loopback interface."""
    cleaned = host.strip().lower().strip("[]")
    if cleaned in LOOPBACK_HOSTNAMES:
        return True
    addr = _parse_ip(cleaned)
    return addr is not None and addr.is_loopback


def is_tailscale_host(host: str) -> bool:
    """Return True if host is a private Tailscale MagicDNS (*.ts.net) or CGNAT (100.64.0.0/10) host."""
    cleaned = host.strip().lower().strip("[]").rstrip(".")
    if cleaned.endswith(".ts.net") and len(cleaned) > len(".ts.net"):
        return True
    addr = _parse_ip(cleaned)
    return isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_CGNAT_NET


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


def _is_admin_only_path(path: str) -> bool:
    """Return True for endpoints strictly restricted to role == 'admin'."""
    if path == "/api/settings" or path.startswith("/api/settings/"):
        return True
    if path == "/api/libraries" or path.startswith("/api/libraries/"):
        return True
    if path == "/api/fs" or path.startswith("/api/fs/"):
        return True
    if path == "/api/ops" or path.startswith("/api/ops/"):
        return True
    if (path == "/api/analytics" or path.startswith("/api/analytics/")) and path != "/api/analytics/event":
        return True
    if (
        path == "/api/cloud/approve"
        or path.startswith("/api/cloud/approve/")
        or path.startswith("/api/cloud/approvals/")
        or path == "/api/cloud/models/refresh"
    ):
        return True
    return path == "/api/auth/users" or path.startswith("/api/auth/users/")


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


def _get_scope_peer_ip(scope: Scope) -> str:
    client = scope.get("client")
    if client and len(client) >= 1 and client[0]:
        return str(client[0]).strip()
    return ""


def _extract_client_ip(headers: dict[bytes, bytes], scope: Scope) -> str:
    """Resolve real client IP, trusting forwarded headers ONLY from loopback/trusted proxy peers."""
    peer_ip = _get_scope_peer_ip(scope)
    if is_trusted_proxy_peer(peer_ip):
        cf_ip = headers.get(b"cf-connecting-ip")
        if cf_ip:
            cf_str = cf_ip.decode("latin-1").strip()
            parsed_cf = _parse_ip(cf_str)
            if parsed_cf is not None:
                return str(parsed_cf)
            if cf_str:
                return cf_str

        xff = headers.get(b"x-forwarded-for")
        if xff:
            hops = [part.strip() for part in xff.decode("latin-1").split(",") if part.strip()]
            # Walk right-to-left to pick the first untrusted client hop (defeats XFF spoofing)
            for hop in reversed(hops):
                if not is_trusted_proxy_peer(hop):
                    parsed_hop = _parse_ip(hop)
                    return str(parsed_hop) if parsed_hop is not None else hop
            if hops:
                parsed_first = _parse_ip(hops[0])
                return str(parsed_first) if parsed_first is not None else hops[0]

    return peer_ip or "unknown"


def extract_request_client_ip(request: Request) -> str:
    """Resolve real client IP from a Starlette/FastAPI Request using trusted-proxy rules."""
    headers = {k.lower(): v for k, v in request.scope.get("headers", [])}
    return _extract_client_ip(headers, request.scope)


def _compute_remote_flags(
    headers: dict[bytes, bytes],
    scope: Scope,
    hostname: str,
    *,
    allow_test_hosts: bool,
) -> tuple[bool, bool, bool]:
    """Compute (is_remote, is_true_loopback, is_edge_proxy) using TCP peer socket IP + Host.

    NEVER grants is_remote=False based on the HTTP Host header alone.
    """
    peer_ip = _get_scope_peer_ip(scope)
    is_asgi_testclient = peer_ip == "testclient"
    peer_is_loopback = is_loopback_peer(peer_ip)

    is_edge_proxy = headers.get(b"x-mirrormere-edge", b"").decode("latin-1").strip() == "1"
    trusted_proxy = is_trusted_proxy_peer(peer_ip)
    has_cf_header = trusted_proxy and bool(headers.get(b"cf-connecting-ip", b"").strip())

    forwarded_remote = False
    if trusted_proxy and headers.get(b"x-forwarded-for"):
        client_ip = _extract_client_ip(headers, scope)
        if not is_loopback_peer(client_ip):
            forwarded_remote = True

    host_is_local = is_loopback_host(hostname) or (
        hostname in TEST_HOSTNAMES
        and (is_asgi_testclient or (allow_test_hosts and peer_is_loopback))
    )
    peer_is_local = peer_is_loopback or is_asgi_testclient

    is_true_loopback = (
        peer_is_loopback
        and is_loopback_host(hostname)
        and not is_edge_proxy
        and not has_cf_header
        and not forwarded_remote
    )
    is_remote = (
        is_edge_proxy
        or has_cf_header
        or forwarded_remote
        or not peer_is_local
        or not host_is_local
    )
    return is_remote, is_true_loopback, is_edge_proxy


def is_request_remote(request: Request) -> bool:
    """Return whether request is remote, preferring the middleware's peer-validated classification."""
    cached = getattr(request.state, "is_remote", None)
    if isinstance(cached, bool):
        return cached
    headers = {k.lower(): v for k, v in request.scope.get("headers", [])}
    parsed = _parse_host_header(request.headers.get("host", ""))
    hostname = parsed[0] if parsed is not None else ""
    is_remote, _, _ = _compute_remote_flags(
        headers,
        request.scope,
        hostname,
        allow_test_hosts=False,
    )
    return is_remote


def is_request_true_loopback(request: Request) -> bool:
    """Return True only for a real loopback TCP peer (or local TestClient with loopback/testserver host)."""
    cached = getattr(request.state, "is_true_loopback", None)
    if isinstance(cached, bool) and cached:
        return True
    return not is_request_remote(request)


_DEFAULT_CSP = (
    b"default-src 'self'; "
    b"script-src 'self'; "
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
    """Pure ASGI middleware enforcing anti-DNS-rebinding Host checks, peer loopback auth, scopes/roles, Origin/Sec-Fetch-Site, and CSRF."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        csrf_token: str,
        allowed_ports: Iterable[int] | None = None,
        extra_allowed_hosts: Iterable[str] = (),
        allow_test_hosts: bool = False,
        bearer_token: str | None = None,
        db: object | None = None,
        read_only_mode: bool = False,
        data_dir: Path | None = None,
        use_keyring: bool = True,
    ) -> None:
        self.app = app
        self.csrf_token = csrf_token
        self.allowed_ports = (
            frozenset(int(p) for p in allowed_ports) if allowed_ports is not None else None
        )
        self.allow_test_hosts = bool(allow_test_hosts)
        hostnames = set(LOOPBACK_HOSTNAMES)
        if self.allow_test_hosts:
            hostnames.update(TEST_HOSTNAMES)
        for h in extra_allowed_hosts:
            cleaned = h.strip().lower().strip("[]")
            if cleaned:
                hostnames.add(cleaned)
        self.allowed_hostnames = frozenset(hostnames)
        self.bearer_token = bearer_token.strip() if bearer_token else None
        self.db = db
        self.read_only_mode = read_only_mode
        self.data_dir = data_dir
        self.use_keyring = use_keyring

    def _resolve_local_admin_principal(self) -> auth_core.AuthenticatedPrincipal:
        """Resolve local loopback auto-admin principal (maps to first active admin user or synthetic local admin)."""
        if self.db is not None:
            try:
                with self.db.read_conn() as conn:  # type: ignore[attr-defined]
                    row = conn.execute(
                        """
                        SELECT id, username, display_name, role
                        FROM auth_users
                        WHERE disabled = 0
                        ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, id ASC
                        LIMIT 1
                        """
                    ).fetchone()
                if row is not None:
                    return auth_core.AuthenticatedPrincipal(
                        user_id=int(row["id"]),
                        username=str(row["username"]),
                        display_name=str(row["display_name"]),
                        role="admin",
                        auth_method="local",
                        scopes="full",
                    )
            except Exception:
                pass
        return auth_core.AuthenticatedPrincipal(
            user_id=0,
            username="local",
            display_name="Local Admin",
            role="admin",
            auth_method="local",
            scopes="full",
        )

    def _authenticate_request(
        self,
        headers: dict[bytes, bytes],
        scope: Scope,
    ) -> auth_core.AuthenticatedPrincipal | None:
        """Authenticate request and attach AuthenticatedPrincipal onto scope['state']['principal']."""
        principal: auth_core.AuthenticatedPrincipal | None = None

        auth_raw = headers.get(b"authorization", b"").decode("latin-1").strip()
        if auth_raw:
            parts = auth_raw.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                raw_bearer = parts[1].strip()
                if self.bearer_token is not None and hmac.compare_digest(
                    raw_bearer, self.bearer_token
                ):
                    principal = auth_core.AuthenticatedPrincipal(
                        user_id=0,
                        username="tailscale-admin",
                        display_name="Admin",
                        role="admin",
                        auth_method="static_bearer",
                        scopes="full",
                    )
                elif self.db is not None:
                    principal = auth_core.verify_api_bearer_token(
                        self.db,  # type: ignore[arg-type]
                        raw_bearer,
                        client_ip=_extract_client_ip(headers, scope),
                        read_only_db=self.read_only_mode,
                    )

        if principal is None and self.db is not None:
            sess_cookie = _extract_cookie(headers, auth_core.SESSION_COOKIE_NAME)
            if sess_cookie:
                principal = auth_core.verify_session_token(
                    self.db,  # type: ignore[arg-type]
                    sess_cookie,
                    require_mfa_verified=True,
                    data_dir=self.data_dir,
                    use_keyring=self.use_keyring,
                )

        scope.setdefault("state", {})["principal"] = principal
        return principal

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        peer_ip = _get_scope_peer_ip(scope)
        is_asgi_testclient = peer_ip == "testclient"

        # 1. Anti-DNS-rebinding Host header check
        #    `testserver` is ONLY accepted for in-process Starlette TestClient or loopback peer with allow_test_hosts=True.
        allow_testserver = is_asgi_testclient or (
            self.allow_test_hosts and is_loopback_peer(peer_ip)
        )
        effective_allowed_hosts = (
            self.allowed_hostnames | TEST_HOSTNAMES
            if allow_testserver
            else self.allowed_hostnames - TEST_HOSTNAMES
        )

        raw_host_bytes = headers.get(b"host")
        if not raw_host_bytes:
            await _send_json_error(send, 403, "Missing Host header")
            return
        parsed_host = _parse_host_header(raw_host_bytes.decode("latin-1"))
        if parsed_host is None or not _host_is_allowed(
            parsed_host[0],
            parsed_host[1],
            allowed_hostnames=effective_allowed_hosts,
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

        is_remote, is_true_loopback, is_edge_proxy = _compute_remote_flags(
            headers,
            scope,
            hostname,
            allow_test_hosts=self.allow_test_hosts,
        )
        state = scope.setdefault("state", {})
        state["is_remote"] = is_remote
        state["is_true_loopback"] = is_true_loopback
        state["is_edge_proxy"] = is_edge_proxy
        state["principal"] = None

        principal: auth_core.AuthenticatedPrincipal | None = None
        has_explicit_auth = bool(
            headers.get(b"authorization") or _extract_cookie(headers, auth_core.SESSION_COOKIE_NAME)
        )

        # 2. Authentication gate:
        #    - Always enforced on remote hosts or non-loopback TCP peers via session cookie
        #      (Passkey / Password+TOTP MFA) OR revocable per-device Bearer token.
        #    - Also enforced whenever legacy static --bearer-token is configured.
        #    - On local loopback without explicit credentials, resolves local auto-admin principal.
        if not is_public_share and is_protected_surface:
            if has_explicit_auth or is_remote or self.bearer_token is not None:
                principal = self._authenticate_request(headers, scope)
            if principal is None and not is_remote and self.bearer_token is None:
                principal = self._resolve_local_admin_principal()
                state["principal"] = principal

            if (
                path not in _PUBLIC_AUTH_PATHS
                and (is_remote or self.bearer_token is not None)
                and principal is None
            ):
                await _send_json_error(
                    send,
                    401,
                    "Authentication required",
                    extra_headers=[(b"www-authenticate", b'Bearer realm="Mirrormere"')],
                )
                return

        # 3. Never expose raw host filesystem directory browser over public/edge remote access.
        #    Allow GET /api/fs/browse and POST /api/fs/mkdir strictly for authenticated direct
        #    Tailscale admin sessions (so headless homelab libraries/inboxes can be configured remotely).
        if is_remote and (path == "/api/fs" or path.startswith("/api/fs/")):
            allow_tailscale_browse = (
                (
                    (method == "GET" and path == "/api/fs/browse")
                    or (method == "POST" and path == "/api/fs/mkdir")
                )
                and principal is not None
                and principal.role == "admin"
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

        # 5. Enforce Bearer Token Scopes:
        #    A bearer token with scopes == "read" (or anything != "full") is rejected (403)
        #    on all mutating HTTP methods except explicit read-only query POST endpoints.
        if (
            principal is not None
            and principal.auth_method == "bearer_token"
            and principal.scopes != "full"
            and method in MUTATING_METHODS
            and not is_public_share
            and path not in _READ_ONLY_QUERY_POST_PATHS
        ):
            await _send_json_error(
                send,
                403,
                "Read-only API token cannot perform mutating requests",
            )
            return

        # 6. Enforce Admin Role on sensitive/administrative API routes
        if (
            not is_public_share
            and path not in _PUBLIC_AUTH_PATHS
            and principal is not None
            and principal.role != "admin"
            and _is_admin_only_path(path)
        ):
            await _send_json_error(send, 403, "Admin role required")
            return

        # 7. Mutating request checks: Sec-Fetch-Site, Origin, and CSRF token
        #    Per-device API bearer tokens (`mmt_*`, auth_method == 'bearer_token') are immune to browser CSRF;
        #    legacy static `--bearer-token` keeps CSRF enforcement for existing companion web clients.
        if method in MUTATING_METHODS and not is_public_share:
            is_device_api_token = (
                principal is not None and principal.auth_method == "bearer_token"
            )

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
                    if parsed_origin.scheme not in ("http", "https") or not _host_is_allowed(
                        origin_host,
                        parsed_origin.port,
                        allowed_hostnames=effective_allowed_hosts,
                        allowed_ports=self.allowed_ports,
                    ):
                        await _send_json_error(send, 403, "Forbidden Origin header")
                        return

                if path.startswith("/api/") and path != "/api/public/beacon":
                    provided_csrf = headers.get(_CSRF_HEADER_BYTES, b"").decode("latin-1").strip()
                    if not provided_csrf or not hmac.compare_digest(
                        provided_csrf, self.csrf_token
                    ):
                        await _send_json_error(send, 403, "Invalid or missing CSRF token")
                        return

        # 8. Enforce Admin Role on permanent asset deletion (`POST /api/assets/{id}/delete` with mode == "permanent")
        downstream_receive = receive
        if (
            method == "POST"
            and principal is not None
            and principal.role != "admin"
            and _ASSET_DELETE_PATH_RE.fullmatch(path) is not None
        ):
            body_chunks: list[bytes] = []
            total_bytes = 0
            more_body = True
            while more_body:
                msg = await receive()
                if msg.get("type") != "http.request":
                    break
                chunk = msg.get("body", b"")
                total_bytes += len(chunk)
                if total_bytes > _MAX_INSPECT_BODY_BYTES:
                    await _send_json_error(send, 413, "Request body too large")
                    return
                body_chunks.append(chunk)
                more_body = bool(msg.get("more_body", False))

            raw_body = b"".join(body_chunks)
            try:
                parsed_payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                parsed_payload = {}
            if (
                isinstance(parsed_payload, dict)
                and str(parsed_payload.get("mode", "trash")).strip().lower() == "permanent"
            ):
                await _send_json_error(
                    send,
                    403,
                    "Admin role required for permanent asset deletion",
                )
                return

            replayed = False

            async def _replay_receive() -> Message:
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": raw_body, "more_body": False}
                return await receive()

            downstream_receive = _replay_receive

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
                    resp_headers.append(
                        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")
                    )
                if b"content-security-policy" not in existing_names:
                    resp_headers.append((b"content-security-policy", _DEFAULT_CSP))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.app(scope, downstream_receive, send_with_security_headers)
