"""Localhost security middleware: Host allowlist, Origin/Sec-Fetch-Site checks, CSRF, and bind guard."""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
from collections.abc import Iterable
from urllib.parse import urlparse

from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSRF_HEADER = "X-Mirrormere-CSRF"
_CSRF_HEADER_BYTES = CSRF_HEADER.lower().encode("ascii")

MUTATING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
TEST_HOSTNAMES = frozenset({"testserver"})
ALLOWED_SEC_FETCH_SITES = frozenset({"same-origin", "none"})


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
    return not (allowed_ports is not None and port is not None and port not in allowed_ports)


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

        is_public_share = _is_public_share_path(path)

        # 2. Optional remote/Tailscale bearer authentication on /api/* and /media/*
        #    (allows / SPA shell, /manifest.webmanifest, /icon.svg, /assets/*, and /s/*
        #     public shared album links, which enforce their own 24-byte token, expiry,
        #     revocation, optional password + HttpOnly HMAC cookie, and asset membership)
        if (
            not is_public_share
            and self.bearer_token is not None
            and (
                path == "/api"
                or path.startswith("/api/")
                or path == "/media"
                or path.startswith("/media/")
            )
        ):
            auth_raw = headers.get(b"authorization", b"").decode("latin-1").strip()
            parts = auth_raw.split(None, 1)
            token_ok = (
                len(parts) == 2
                and parts[0].lower() == "bearer"
                and hmac.compare_digest(parts[1].strip(), self.bearer_token)
            )
            if not token_ok:
                await _send_json_error(
                    send,
                    401,
                    "Missing or invalid bearer token",
                    extra_headers=[(b"www-authenticate", b'Bearer realm="Mirrormere"')],
                )
                return

        # 3. Mutating request checks: Sec-Fetch-Site, Origin, and CSRF token
        #    Public share unlock forms (POST /s/{token}/unlock) bypass CSRF/bearer checks
        #    while all /api/* endpoints (including /api/share/* and /api/inbox/*) remain strictly protected.
        if method in MUTATING_METHODS and not is_public_share:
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
                if b"referrer-policy" not in existing_names:
                    resp_headers.append((b"referrer-policy", b"same-origin"))
                message = {**message, "headers": resp_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)
