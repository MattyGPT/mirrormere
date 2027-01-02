#!/usr/bin/env python3
"""Headless real-browser visual smoke & CSP verification for Mirrormere.

Boots an ephemeral Mirrormere FastAPI server backed by a temporary SQLite
catalog containing two synthetic sample photos, then drives real headless
Chromium (using Playwright's Python API when installed, or direct Chromium
DevTools Protocol over raw TCP sockets + httpx otherwise) to verify:

  1. ``/`` (main React SPA): renders cleanly in Dark & Light themes with zero
     uncaught page errors, zero console errors, and zero CSP script violations.
  2. ``/about`` (public product homepage): served with strict ``script-src 'self'``
     CSP (no ``'unsafe-inline'``), renders cleanly, interactive ``#theme-toggle``
     switches dark <-> light with zero console/page/CSP errors.
  3. Captures Dark & Light PNG screenshots to ``--out-dir``.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import uvicorn
from PIL import Image, ImageDraw

# Ensure repo backend is importable if invoked directly without editable install
_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from mirrormere.api.app import create_app  # noqa: E402
from mirrormere.config import BootstrapConfig  # noqa: E402
from mirrormere.db.connection import Database  # noqa: E402
from mirrormere.db.queries import libraries as libs_q  # noqa: E402
from mirrormere.models import LibraryCreate  # noqa: E402
from mirrormere.resources import get_frontend_dist_dir  # noqa: E402
from mirrormere.worker import run_worker_once  # noqa: E402
from mirrormere.worker.handlers.scanner import reconcile_library  # noqa: E402

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

_DARK_COLORS_TOML = """\
background = "#1a1b26"
foreground = "#c0caf5"
accent = "#7aa2f7"
color1 = "#f7768e"
color2 = "#9ece6a"
color3 = "#e0af68"
color8 = "#7882b0"
"""

_LIGHT_COLORS_TOML = """\
background = "#f5f6fa"
foreground = "#1e2030"
accent = "#1e66d0"
color1 = "#c61a3b"
color2 = "#257926"
color3 = "#9a5b00"
color8 = "#525a75"
"""

_CSP_LISTENER_INIT_SCRIPT = """\
(() => {
  window.__mmCspViolations = window.__mmCspViolations || [];
  window.addEventListener('securitypolicyviolation', (ev) => {
    window.__mmCspViolations.push({
      effectiveDirective: ev.effectiveDirective || ev.violatedDirective || '',
      blockedURI: ev.blockedURI || '',
      sourceFile: ev.sourceFile || '',
      lineNumber: ev.lineNumber || 0,
      disposition: ev.disposition || '',
    });
  });
})();
"""


@dataclass
class PageDiagnostics:
    """Collected errors and violations for a single page check."""

    page_errors: list[str] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    csp_violations: list[dict[str, Any]] = field(default_factory=list)

    def has_failures(self) -> bool:
        return bool(self.page_errors or self.console_errors or self.csp_violations)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return int(sock.getsockname()[1])


def _create_synthetic_photos(library_dir: Path) -> list[Path]:
    """Generate two deterministic high-contrast synthetic JPEG photos for smoke testing."""
    library_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    # Photo 1: Landscape sunset ridge (1200x800)
    p1 = library_dir / "01_alpenglow_ridge.jpg"
    img1 = Image.new("RGB", (1200, 800))
    draw1 = ImageDraw.Draw(img1)
    for y in range(800):
        t = y / 799.0
        r = int(28 + 205 * (1.0 - abs(t - 0.45) * 1.4))
        g = int(34 + 120 * max(0.0, 1.0 - abs(t - 0.52) * 2.0))
        b = int(68 + 110 * (1.0 - t))
        draw1.line([(0, y), (1200, y)], fill=(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
    draw1.polygon([(0, 800), (0, 560), (260, 410), (540, 520), (880, 350), (1200, 490), (1200, 800)], fill=(26, 29, 46))
    draw1.ellipse((860, 130, 980, 250), fill=(255, 224, 152))
    img1.save(p1, format="JPEG", quality=90)
    created.append(p1)

    # Photo 2: Portrait botanical study (900x1200)
    p2 = library_dir / "02_botanical_glasshouse.jpg"
    img2 = Image.new("RGB", (900, 1200))
    draw2 = ImageDraw.Draw(img2)
    for y in range(1200):
        t = y / 1199.0
        r = int(22 + 34 * (1.0 - t))
        g = int(68 + 112 * (1.0 - t * 0.6))
        b = int(64 + 88 * t)
        draw2.line([(0, y), (900, y)], fill=(r, g, b))
    draw2.rounded_rectangle((120, 150, 780, 1050), radius=36, outline=(224, 244, 232), width=12)
    draw2.ellipse((240, 320, 660, 740), fill=(158, 206, 106), outline=(26, 46, 36), width=8)
    img2.save(p2, format="JPEG", quality=90)
    created.append(p2)

    return created


def _write_theme_toml(theme_dir: Path, mode: str) -> None:
    theme_dir.mkdir(parents=True, exist_ok=True)
    content = _LIGHT_COLORS_TOML if mode == "light" else _DARK_COLORS_TOML
    (theme_dir / "colors.toml").write_text(content, encoding="utf-8")


def _extract_csp_directive(csp_header: str, directive: str) -> str:
    for part in csp_header.split(";"):
        cleaned = part.strip()
        if cleaned == directive or cleaned.startswith(f"{directive} "):
            return cleaned
    return ""


def _verify_http_preflight(base_url: str) -> dict[str, Any]:
    """Check HTTP health, SPA HTML, synthetic assets, and strict /about CSP headers."""
    with httpx.Client(timeout=10.0) as client:
        spa_resp = client.get(f"{base_url}/")
        if spa_resp.status_code != 200 or "text/html" not in spa_resp.headers.get("content-type", ""):
            raise RuntimeError(f"GET / failed: status={spa_resp.status_code}")
        if '<div id="root">' not in spa_resp.text:
            raise RuntimeError("GET / did not serve built React SPA HTML (<div id=\"root\"> missing)")
        spa_csp = spa_resp.headers.get("content-security-policy", "")
        spa_script_src = _extract_csp_directive(spa_csp, "script-src")
        if "'self'" not in spa_script_src or "'unsafe-inline'" in spa_script_src:
            raise RuntimeError(f"GET / CSP script-src is not strict 'self': {spa_csp!r}")

        assets_resp = client.get(f"{base_url}/api/assets")
        if assets_resp.status_code != 200:
            raise RuntimeError(f"GET /api/assets failed: status={assets_resp.status_code}")
        assets_data = assets_resp.json()
        items = assets_data.get("items") if isinstance(assets_data, dict) else []
        if not isinstance(items, list) or len(items) < 2:
            raise RuntimeError(f"Expected >= 2 synthetic assets indexed, got {len(items) if isinstance(items, list) else assets_data!r}")

        about_resp = client.get(f"{base_url}/about")
        if about_resp.status_code != 200 or "text/html" not in about_resp.headers.get("content-type", ""):
            raise RuntimeError(f"GET /about failed: status={about_resp.status_code}")
        about_csp = about_resp.headers.get("content-security-policy", "")
        about_script_src = _extract_csp_directive(about_csp, "script-src")
        if "'self'" not in about_script_src or "'unsafe-inline'" in about_script_src:
            raise RuntimeError(f"GET /about CSP script-src is not strict 'self': {about_csp!r}")

    return {
        "indexed_assets": len(items),
        "spa_script_src": spa_script_src,
        "about_script_src": about_script_src,
    }


def _find_chromium_binary(explicit: str | None = None) -> str | None:
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
        raise FileNotFoundError(f"Specified Chromium binary not found or not executable: {explicit}")

    env_bin = os.environ.get("CHROME_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)

    for candidate in (
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate

    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _save_png(path: Path, png_bytes: bytes) -> int:
    if not png_bytes.startswith(_PNG_MAGIC):
        raise RuntimeError(f"Captured screenshot {path.name} is not a valid PNG ({len(png_bytes)} bytes)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)
    return len(png_bytes)


class _MinimalWebSocket:
    """Minimal pure-stdlib RFC 6455 client for local Chromium CDP (zero extra deps)."""

    def __init__(self, ws_url: str, *, timeout: float = 20.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Only local ws:// CDP URLs are supported, got: {ws_url!r}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(request)

        header_bytes = self._recv_until(b"\r\n\r\n")
        header_text = header_bytes.decode("iso-8859-1")
        status_line = header_text.split("\r\n", 1)[0]
        if " 101 " not in status_line:
            raise RuntimeError(f"WebSocket handshake failed: {status_line!r}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in header_text:
            raise RuntimeError("WebSocket Sec-WebSocket-Accept mismatch")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise EOFError("CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _recv_until(self, marker: bytes) -> bytes:
        while True:
            idx = self._buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                out = bytes(self._buf[:end])
                del self._buf[:end]
                return out
            chunk = self._sock.recv(4096)
            if not chunk:
                raise EOFError("CDP WebSocket closed during handshake")
            self._buf.extend(chunk)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, *, timeout: float | None = None) -> str:
        prev_timeout = self._sock.gettimeout()
        if timeout is not None:
            self._sock.settimeout(timeout)
        try:
            chunks: list[bytes] = []
            while True:
                b1, b2 = self._recv_exact(2)
                fin = bool(b1 & 0x80)
                opcode = b1 & 0x0F
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                if length == 126:
                    (length,) = struct.unpack("!H", self._recv_exact(2))
                elif length == 127:
                    (length,) = struct.unpack("!Q", self._recv_exact(8))
                mask = self._recv_exact(4) if masked else b""
                payload = self._recv_exact(length)
                if masked:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

                if opcode == 0x9:  # Ping
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0xA:  # Pong
                    continue
                if opcode == 0x8:  # Close
                    raise EOFError("CDP WebSocket received Close frame")
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8")
        finally:
            if timeout is not None:
                self._sock.settimeout(prev_timeout)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._send_frame(0x8, b"")
        with contextlib.suppress(OSError):
            self._sock.close()


class _CDPPageSession:
    """High-level Chromium DevTools Protocol session for a single page target."""

    def __init__(self, ws_url: str, *, timeout: float = 25.0) -> None:
        self._ws = _MinimalWebSocket(ws_url, timeout=timeout)
        self._next_id = 0
        self._timeout = timeout
        self._diag = PageDiagnostics()
        self._load_count = 0

    def close(self) -> None:
        self._ws.close()

    def reset_diagnostics(self) -> None:
        self._diag = PageDiagnostics()

    def current_diagnostics(self) -> PageDiagnostics:
        return self._diag

    def _handle_event(self, msg: dict[str, Any]) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "Page.loadEventFired":
            self._load_count += 1
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            text = details.get("text") or "Uncaught exception"
            exc_obj = details.get("exception") or {}
            desc = exc_obj.get("description") or exc_obj.get("value") or ""
            self._diag.page_errors.append(f"{text}: {desc}" if desc else str(text))
        elif method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                args = params.get("args") or []
                rendered = " ".join(
                    str(a.get("value") if "value" in a else a.get("description") or a.get("type", ""))
                    for a in args
                ).strip()
                if rendered:
                    self._diag.console_errors.append(rendered)
                    if "content security policy" in rendered.lower():
                        self._diag.csp_violations.append({"source": "console", "message": rendered})
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") == "error":
                text = str(entry.get("text") or "").strip()
                url = str(entry.get("url") or "").strip()
                line = f"{text} ({url})" if url else text
                if line:
                    self._diag.console_errors.append(line)
                    if "content security policy" in line.lower():
                        self._diag.csp_violations.append({"source": "log", "message": line})

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        req_id = self._next_id
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        self._ws.send_text(json.dumps(payload))

        deadline = time.monotonic() + self._timeout
        while True:
            remaining = max(0.1, deadline - time.monotonic())
            raw = self._ws.recv_text(timeout=remaining)
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result") or {}
            if "method" in msg:
                self._handle_event(msg)

    def drain_events(self, duration: float = 0.25) -> None:
        end = time.monotonic() + duration
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            try:
                raw = self._ws.recv_text(timeout=min(0.1, remaining))
            except TimeoutError:
                continue
            msg = json.loads(raw)
            if "method" in msg:
                self._handle_event(msg)

    def eval_js(self, expression: str) -> Any:
        result = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"JS evaluation error: {result['exceptionDetails']}")
        return (result.get("result") or {}).get("value")

    def wait_for_condition(self, js_expr: str, *, timeout: float = 15.0, desc: str = "condition") -> Any:
        deadline = time.monotonic() + timeout
        last_val: Any = None
        while time.monotonic() < deadline:
            self.drain_events(0.1)
            last_val = self.eval_js(js_expr)
            if last_val:
                return last_val
            time.sleep(0.15)
        raise TimeoutError(f"Timed out waiting for {desc} (last={last_val!r})")

    def navigate(self, url: str) -> None:
        before_loads = self._load_count
        self.send("Page.navigate", {"url": url})
        deadline = time.monotonic() + self._timeout
        while self._load_count <= before_loads and time.monotonic() < deadline:
            self.drain_events(0.15)
            state = self.eval_js("document.readyState")
            if state == "complete":
                break

    def collect_dom_csp_violations(self) -> None:
        dom_violations = self.eval_js("window.__mmCspViolations || []")
        if isinstance(dom_violations, list):
            for entry in dom_violations:
                if isinstance(entry, dict):
                    self._diag.csp_violations.append(entry)

    def screenshot_png(self) -> bytes:
        res = self.send("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        data_b64 = res.get("data")
        if not isinstance(data_b64, str) or not data_b64:
            raise RuntimeError("CDP Page.captureScreenshot returned empty payload")
        return base64.b64decode(data_b64)


def _run_checks_cdp(
    *,
    base_url: str,
    theme_dir: Path,
    out_dir: Path,
    chromium_bin: str,
    width: int,
    height: int,
    timeout: float,
) -> dict[str, Any]:
    """Drive headless Chromium directly over CDP with zero Playwright dependency."""
    profile_dir = Path(tempfile.mkdtemp(prefix="mirrormere-cdp-profile-"))
    cmd = [
        chromium_bin,
        "--headless=new",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--disable-background-networking",
        "--mute-audio",
        f"--window-size={width},{height}",
        "--no-sandbox",
        "about:blank",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    session: _CDPPageSession | None = None
    try:
        active_port_file = profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + min(timeout, 20.0)
        debug_port: int | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr_out = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(
                    f"Headless Chromium exited early (code={proc.returncode}): {stderr_out[:600]}"
                )
            if active_port_file.is_file():
                lines = active_port_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                if lines and lines[0].strip().isdigit():
                    debug_port = int(lines[0].strip())
                    break
            time.sleep(0.1)

        if debug_port is None:
            raise TimeoutError("Timed out waiting for Chromium DevToolsActivePort")

        ws_url: str | None = None
        with httpx.Client(timeout=5.0) as client:
            for _ in range(40):
                try:
                    resp = client.get(f"http://127.0.0.1:{debug_port}/json/list")
                    if resp.status_code == 200:
                        targets = resp.json()
                        for target in targets:
                            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                                ws_url = str(target["webSocketDebuggerUrl"])
                                break
                        if ws_url:
                            break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)

        if not ws_url:
            raise RuntimeError("Could not discover Chromium CDP page target webSocketDebuggerUrl")

        session = _CDPPageSession(ws_url, timeout=timeout)
        session.send("Page.enable")
        session.send("Runtime.enable")
        session.send("Log.enable")
        session.send("Emulation.setDeviceMetricsOverride", {
            "width": width,
            "height": height,
            "deviceScaleFactor": 1,
            "mobile": False,
        })
        session.send("Page.addScriptToEvaluateOnNewDocument", {"source": _CSP_LISTENER_INIT_SCRIPT})

        screenshots: dict[str, dict[str, Any]] = {}
        page_reports: dict[str, dict[str, Any]] = {}

        # 1. Main SPA '/' — Dark Theme
        _write_theme_toml(theme_dir, "dark")
        session.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": "dark"}]},
        )
        session.reset_diagnostics()
        session.navigate(f"{base_url}/")
        session.wait_for_condition(
            "Boolean(document.querySelector('#root') && document.querySelector('#root').innerText.trim().length > 20 "
            "&& document.documentElement.dataset.themeScheme === 'dark')",
            timeout=timeout,
            desc="SPA dark render",
        )
        session.drain_events(0.5)
        session.collect_dom_csp_violations()
        diag = session.current_diagnostics()
        page_reports["spa_dark"] = {
            "url": f"{base_url}/",
            "theme": "dark",
            "page_errors": diag.page_errors,
            "console_errors": diag.console_errors,
            "csp_violations": diag.csp_violations,
        }
        if diag.has_failures():
            raise RuntimeError(f"SPA dark check failed: {page_reports['spa_dark']}")
        spa_dark_path = out_dir / "spa-dark.png"
        screenshots["spa_dark"] = {
            "path": str(spa_dark_path),
            "bytes": _save_png(spa_dark_path, session.screenshot_png()),
        }

        # 2. Main SPA '/' — Light Theme
        _write_theme_toml(theme_dir, "light")
        session.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": "light"}]},
        )
        session.reset_diagnostics()
        session.navigate(f"{base_url}/")
        session.wait_for_condition(
            "Boolean(document.querySelector('#root') && document.querySelector('#root').innerText.trim().length > 20 "
            "&& document.documentElement.dataset.themeScheme === 'light')",
            timeout=timeout,
            desc="SPA light render",
        )
        session.drain_events(0.5)
        session.collect_dom_csp_violations()
        diag = session.current_diagnostics()
        page_reports["spa_light"] = {
            "url": f"{base_url}/",
            "theme": "light",
            "page_errors": diag.page_errors,
            "console_errors": diag.console_errors,
            "csp_violations": diag.csp_violations,
        }
        if diag.has_failures():
            raise RuntimeError(f"SPA light check failed: {page_reports['spa_light']}")
        spa_light_path = out_dir / "spa-light.png"
        screenshots["spa_light"] = {
            "path": str(spa_light_path),
            "bytes": _save_png(spa_light_path, session.screenshot_png()),
        }

        # 3. Public product page '/about' — Dark & Light Theme + strict CSP script check
        session.send(
            "Emulation.setEmulatedMedia",
            {"features": [{"name": "prefers-color-scheme", "value": "dark"}]},
        )
        session.reset_diagnostics()
        session.navigate(f"{base_url}/about")
        session.wait_for_condition(
            "Boolean(document.getElementById('theme-toggle') && document.body.innerText.trim().length > 100)",
            timeout=timeout,
            desc="/about render",
        )
        session.drain_events(0.4)
        # Ensure we start on dark theme for about-dark.png
        cur_theme = session.eval_js("document.documentElement.getAttribute('data-theme')")
        if cur_theme == "light":
            session.eval_js("document.getElementById('theme-toggle').click()")
            session.wait_for_condition(
                "document.documentElement.getAttribute('data-theme') === 'dark'",
                timeout=5.0,
                desc="/about dark toggle",
            )
        about_dark_path = out_dir / "about-dark.png"
        screenshots["about_dark"] = {
            "path": str(about_dark_path),
            "bytes": _save_png(about_dark_path, session.screenshot_png()),
        }

        # Click #theme-toggle to verify external JS bundle executes cleanly under strict CSP
        session.eval_js("document.getElementById('theme-toggle').click()")
        session.wait_for_condition(
            "document.documentElement.getAttribute('data-theme') === 'light'",
            timeout=5.0,
            desc="/about light toggle via external JS",
        )
        session.drain_events(0.4)
        session.collect_dom_csp_violations()
        diag = session.current_diagnostics()
        page_reports["about"] = {
            "url": f"{base_url}/about",
            "toggled_theme": session.eval_js("document.documentElement.getAttribute('data-theme')"),
            "page_errors": diag.page_errors,
            "console_errors": diag.console_errors,
            "csp_violations": diag.csp_violations,
        }
        if diag.has_failures():
            raise RuntimeError(f"/about check failed: {page_reports['about']}")
        about_light_path = out_dir / "about-light.png"
        screenshots["about_light"] = {
            "path": str(about_light_path),
            "bytes": _save_png(about_light_path, session.screenshot_png()),
        }

        return {
            "backend": "cdp",
            "chromium": chromium_bin,
            "pages": page_reports,
            "screenshots": screenshots,
        }
    finally:
        if session is not None:
            session.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        if proc.stderr is not None:
            proc.stderr.close()
        shutil.rmtree(profile_dir, ignore_errors=True)


def _run_checks_playwright(
    *,
    base_url: str,
    theme_dir: Path,
    out_dir: Path,
    chromium_bin: str | None,
    width: int,
    height: int,
    timeout: float,
) -> dict[str, Any]:
    """Drive headless Chromium via Playwright's Python sync API."""
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    timeout_ms = int(timeout * 1000)
    screenshots: dict[str, dict[str, Any]] = {}
    page_reports: dict[str, dict[str, Any]] = {}

    with sync_playwright() as pw:
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": ["--no-sandbox", "--disable-dev-shm-usage"],
        }
        if chromium_bin:
            launch_kwargs["executable_path"] = chromium_bin
        browser = pw.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(viewport={"width": width, "height": height})
            context.add_init_script(_CSP_LISTENER_INIT_SCRIPT)
            page = context.new_page()
            page.set_default_timeout(timeout_ms)

            diag = PageDiagnostics()

            def _on_pageerror(exc: Any) -> None:
                diag.page_errors.append(str(exc))

            def _on_console(msg: Any) -> None:
                if msg.type == "error":
                    text = str(msg.text)
                    diag.console_errors.append(text)
                    if "content security policy" in text.lower():
                        diag.csp_violations.append({"source": "console", "message": text})

            page.on("pageerror", _on_pageerror)
            page.on("console", _on_console)

            # 1. SPA Dark
            _write_theme_toml(theme_dir, "dark")
            page.emulate_media(color_scheme="dark")
            diag = PageDiagnostics()
            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(document.querySelector('#root') && document.querySelector('#root').innerText.trim().length > 20 "
                "&& document.documentElement.dataset.themeScheme === 'dark')",
                timeout=timeout_ms,
            )
            dom_csp = page.evaluate("() => window.__mmCspViolations || []")
            if isinstance(dom_csp, list):
                diag.csp_violations.extend(v for v in dom_csp if isinstance(v, dict))
            page_reports["spa_dark"] = {
                "url": f"{base_url}/",
                "theme": "dark",
                "page_errors": diag.page_errors,
                "console_errors": diag.console_errors,
                "csp_violations": diag.csp_violations,
            }
            if diag.has_failures():
                raise RuntimeError(f"SPA dark check failed: {page_reports['spa_dark']}")
            spa_dark_path = out_dir / "spa-dark.png"
            screenshots["spa_dark"] = {
                "path": str(spa_dark_path),
                "bytes": _save_png(spa_dark_path, page.screenshot(type="png")),
            }

            # 2. SPA Light
            _write_theme_toml(theme_dir, "light")
            page.emulate_media(color_scheme="light")
            diag = PageDiagnostics()
            page.goto(f"{base_url}/", wait_until="networkidle")
            page.wait_for_function(
                "() => Boolean(document.querySelector('#root') && document.querySelector('#root').innerText.trim().length > 20 "
                "&& document.documentElement.dataset.themeScheme === 'light')",
                timeout=timeout_ms,
            )
            dom_csp = page.evaluate("() => window.__mmCspViolations || []")
            if isinstance(dom_csp, list):
                diag.csp_violations.extend(v for v in dom_csp if isinstance(v, dict))
            page_reports["spa_light"] = {
                "url": f"{base_url}/",
                "theme": "light",
                "page_errors": diag.page_errors,
                "console_errors": diag.console_errors,
                "csp_violations": diag.csp_violations,
            }
            if diag.has_failures():
                raise RuntimeError(f"SPA light check failed: {page_reports['spa_light']}")
            spa_light_path = out_dir / "spa-light.png"
            screenshots["spa_light"] = {
                "path": str(spa_light_path),
                "bytes": _save_png(spa_light_path, page.screenshot(type="png")),
            }

            # 3. /about Dark & Light
            page.emulate_media(color_scheme="dark")
            diag = PageDiagnostics()
            page.goto(f"{base_url}/about", wait_until="networkidle")
            page.wait_for_selector("#theme-toggle", timeout=timeout_ms)
            if page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "light":
                page.click("#theme-toggle")
                page.wait_for_function(
                    "() => document.documentElement.getAttribute('data-theme') === 'dark'",
                    timeout=5000,
                )
            about_dark_path = out_dir / "about-dark.png"
            screenshots["about_dark"] = {
                "path": str(about_dark_path),
                "bytes": _save_png(about_dark_path, page.screenshot(type="png")),
            }

            page.click("#theme-toggle")
            page.wait_for_function(
                "() => document.documentElement.getAttribute('data-theme') === 'light'",
                timeout=5000,
            )
            dom_csp = page.evaluate("() => window.__mmCspViolations || []")
            if isinstance(dom_csp, list):
                diag.csp_violations.extend(v for v in dom_csp if isinstance(v, dict))
            page_reports["about"] = {
                "url": f"{base_url}/about",
                "toggled_theme": page.evaluate("() => document.documentElement.getAttribute('data-theme')"),
                "page_errors": diag.page_errors,
                "console_errors": diag.console_errors,
                "csp_violations": diag.csp_violations,
            }
            if diag.has_failures():
                raise RuntimeError(f"/about check failed: {page_reports['about']}")
            about_light_path = out_dir / "about-light.png"
            screenshots["about_light"] = {
                "path": str(about_light_path),
                "bytes": _save_png(about_light_path, page.screenshot(type="png")),
            }
        finally:
            browser.close()

    return {
        "backend": "playwright",
        "chromium": chromium_bin or "playwright-bundled",
        "pages": page_reports,
        "screenshots": screenshots,
    }


def _parse_viewport(raw: str) -> tuple[int, int]:
    parts = raw.lower().split("x", 1)
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Invalid --viewport {raw!r}; expected WIDTHxHEIGHT (e.g. 1440x900)")
    w, h = int(parts[0]), int(parts[1])
    if w < 320 or h < 240:
        raise ValueError(f"Viewport too small: {w}x{h}")
    return w, h


def run_smoke(
    *,
    out_dir: Path,
    backend: str = "auto",
    chromium_bin: str | None = None,
    frontend_dist: Path | None = None,
    viewport: tuple[int, int] = (1440, 900),
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Boot an isolated Mirrormere server and run full headless Chromium visual smoke checks."""
    dist_dir = get_frontend_dist_dir(explicit=frontend_dist)
    if dist_dir is None:
        raise RuntimeError(
            "Built frontend SPA (frontend/dist/index.html) not found. "
            "Run `cd frontend && pnpm build` first or pass --frontend-dist."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    width, height = viewport

    with tempfile.TemporaryDirectory(prefix="mirrormere-smoke-") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        library_dir = tmp_root / "library"
        theme_dir = tmp_root / "theme"
        _create_synthetic_photos(library_dir)
        _write_theme_toml(theme_dir, "dark")

        cfg = BootstrapConfig(
            data_dir=tmp_root / "data",
            cache_dir=tmp_root / "cache",
            config_dir=tmp_root / "config",
        )
        cfg.ensure_directories()

        db = Database(cfg.catalog_db_path)
        db.migrate(backups_dir=cfg.backups_dir)

        server: uvicorn.Server | None = None
        server_thread: threading.Thread | None = None
        try:
            with db.write_tx() as conn:
                lib = libs_q.create_library(
                    conn,
                    LibraryCreate(name="Smoke Photos", root_path=str(library_dir)),
                )
            reconcile_library(db, lib.id, trigger_source="manual")
            for _ in range(16):
                processed = run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"))
                if processed == 0:
                    break

            port = _pick_free_port()
            base_url = f"http://127.0.0.1:{port}"
            app = create_app(
                config=cfg,
                db=db,
                allowed_ports=(port,),
                theme_dir=theme_dir,
                enable_theme_watcher=False,
                allow_hyprctl=False,
                static_dir=dist_dir,
                use_keyring=False,
                probe_llama_in_status=False,
                pipeline_sse_interval_sec=0.0,
            )

            uv_cfg = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
            )
            server = uvicorn.Server(uv_cfg)
            server_thread = threading.Thread(target=server.run, name="mirrormere-smoke-api", daemon=True)
            server_thread.start()

            deadline = time.monotonic() + min(timeout, 15.0)
            healthy = False
            while time.monotonic() < deadline:
                try:
                    r = httpx.get(f"{base_url}/api/healthz", timeout=1.0)
                    if r.status_code == 200:
                        healthy = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            if not healthy:
                raise TimeoutError(f"Mirrormere server failed to become healthy at {base_url}")

            preflight = _verify_http_preflight(base_url)

            use_playwright = False
            if backend == "playwright":
                use_playwright = True
            elif backend == "auto":
                try:
                    import playwright.sync_api  # type: ignore[import-not-found]  # noqa: F401

                    use_playwright = True
                except ImportError:
                    use_playwright = False

            resolved_chromium = _find_chromium_binary(chromium_bin)
            if use_playwright:
                browser_report = _run_checks_playwright(
                    base_url=base_url,
                    theme_dir=theme_dir,
                    out_dir=out_dir,
                    chromium_bin=resolved_chromium,
                    width=width,
                    height=height,
                    timeout=timeout,
                )
            else:
                if not resolved_chromium:
                    raise RuntimeError(
                        "Neither Playwright nor a local Chromium/Chrome binary was found. "
                        "Install Chromium or pass --chromium /path/to/chromium."
                    )
                browser_report = _run_checks_cdp(
                    base_url=base_url,
                    theme_dir=theme_dir,
                    out_dir=out_dir,
                    chromium_bin=resolved_chromium,
                    width=width,
                    height=height,
                    timeout=timeout,
                )

            summary = {
                "ok": True,
                "base_url": base_url,
                "frontend_dist": str(dist_dir),
                "preflight": preflight,
                **browser_report,
            }
            (out_dir / "smoke-report.json").write_text(
                json.dumps(summary, indent=2),
                encoding="utf-8",
            )
            return summary
        finally:
            if server is not None:
                server.should_exit = True
            if server_thread is not None:
                server_thread.join(timeout=5.0)
            db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run headless Chromium visual smoke + strict CSP checks against Mirrormere."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(tempfile.gettempdir()) / "mirrormere-smoke-out",
        help="Directory where Dark & Light PNG screenshots and smoke-report.json are written.",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "playwright", "cdp"),
        default="auto",
        help="Browser automation driver (default: auto-detect Playwright, fallback to direct Chromium CDP).",
    )
    parser.add_argument(
        "--chromium",
        type=str,
        default=None,
        help="Optional explicit path to Chromium/Chrome executable.",
    )
    parser.add_argument(
        "--frontend-dist",
        type=Path,
        default=None,
        help="Optional explicit path to built frontend/dist directory.",
    )
    parser.add_argument(
        "--viewport",
        type=str,
        default="1440x900",
        help="Viewport dimensions WIDTHxHEIGHT (default: 1440x900).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-check timeout in seconds (default: 30).",
    )
    args = parser.parse_args(argv)

    try:
        viewport = _parse_viewport(args.viewport)
        summary = run_smoke(
            out_dir=args.out_dir.expanduser().resolve(),
            backend=args.backend,
            chromium_bin=args.chromium,
            frontend_dist=args.frontend_dist,
            viewport=viewport,
            timeout=args.timeout,
        )
    except Exception as exc:
        print(f"[smoke_e2e] FAILED: {exc}", file=sys.stderr)
        return 1

    shots = ", ".join(
        f"{name}={Path(info['path']).name} ({info['bytes']:,}B)"
        for name, info in summary["screenshots"].items()
    )
    print(
        f"[smoke_e2e] PASS (backend={summary['backend']}, "
        f"assets={summary['preflight']['indexed_assets']}, "
        f"about_csp={summary['preflight']['about_script_src']!r}, "
        f"screenshots: {shots})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
