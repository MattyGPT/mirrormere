"""Native OS folder picker and read-only in-app directory browser routes."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/fs", tags=["fs"])

DEFAULT_PICKER_TITLE = "Select Folder"
DEFAULT_PICKER_TIMEOUT_SEC = 120.0

_PORTAL_HELPER_SCRIPT = r"""
import json
import os
import secrets
import sys
import urllib.parse

title = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else "Select Folder"
initial_path = sys.argv[2] if len(sys.argv) > 2 else ""
timeout_sec = int(float(sys.argv[3])) if len(sys.argv) > 3 else 120


def decode_uri(uri: str) -> str | None:
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file":
        return None
    return urllib.parse.unquote(parsed.path)


def run_with_gio() -> dict[str, object]:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    unique_name = bus.get_unique_name() or ""
    sender = unique_name.lstrip(":").replace(".", "_")
    token = f"mirrormere_{secrets.token_hex(8)}"
    expected_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    loop = GLib.MainLoop()
    result: dict[str, object] = {}
    state = {"handle_path": expected_path, "done": False}

    def finish(payload: dict[str, object]) -> None:
        if state["done"]:
            return
        state["done"] = True
        result.update(payload)
        if loop.is_running():
            loop.quit()

    def on_response(
        _conn,
        _sender_name,
        obj_path,
        _iface_name,
        _signal_name,
        params,
        *_extra,
    ) -> None:
        if obj_path != state["handle_path"]:
            return
        response_code, results = params.unpack()
        if int(response_code) == 0:
            uris = results.get("uris") or []
            for uri in uris:
                decoded = decode_uri(str(uri))
                if decoded:
                    finish({"status": "selected", "path": decoded})
                    return
            finish({"status": "cancelled", "message": "No local folder URI returned"})
            return
        if int(response_code) == 1:
            finish({"status": "cancelled"})
            return
        finish({"status": "cancelled", "message": "Folder dialog closed before selection"})

    sub_id = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop",
        "org.freedesktop.portal.Request",
        "Response",
        None,
        None,
        Gio.DBusSignalFlags.NONE,
        on_response,
    )

    def on_timeout() -> bool:
        try:
            bus.call_sync(
                "org.freedesktop.portal.Desktop",
                state["handle_path"],
                "org.freedesktop.portal.Request",
                "Close",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
        except Exception:
            pass
        finish({"status": "cancelled", "message": "Folder picker timed out"})
        return False

    timeout_id = GLib.timeout_add_seconds(max(1, timeout_sec), on_timeout)
    try:
        options: dict[str, object] = {
            "handle_token": GLib.Variant("s", token),
            "directory": GLib.Variant("b", True),
            "modal": GLib.Variant("b", True),
            "multiple": GLib.Variant("b", False),
        }
        if initial_path and os.path.isdir(initial_path):
            options["current_folder"] = GLib.Variant(
                "ay", os.fsencode(initial_path) + b"\x00"
            )

        reply = bus.call_sync(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.FileChooser",
            "OpenFile",
            GLib.Variant("(ssa{sv})", ("", title, options)),
            GLib.VariantType("(o)"),
            Gio.DBusCallFlags.NONE,
            10000,
            None,
        )
        returned_path = reply.unpack()[0]
        if returned_path:
            state["handle_path"] = str(returned_path)
        if not state["done"]:
            loop.run()
    finally:
        try:
            GLib.source_remove(timeout_id)
        except Exception:
            pass
        try:
            bus.signal_unsubscribe(sub_id)
        except Exception:
            pass

    return result or {"status": "cancelled"}


def run_with_dbus_python() -> dict[str, object]:
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    unique_name = str(bus.get_unique_name() or "")
    sender = unique_name.lstrip(":").replace(".", "_")
    token = f"mirrormere_{secrets.token_hex(8)}"
    expected_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"

    loop = GLib.MainLoop()
    result: dict[str, object] = {}
    state = {"handle_path": expected_path, "done": False}

    def finish(payload: dict[str, object]) -> None:
        if state["done"]:
            return
        state["done"] = True
        result.update(payload)
        if loop.is_running():
            loop.quit()

    def on_response(response_code, results, path=None) -> None:
        if path and str(path) != state["handle_path"]:
            return
        if int(response_code) == 0:
            uris = results.get("uris") or []
            for uri in uris:
                decoded = decode_uri(str(uri))
                if decoded:
                    finish({"status": "selected", "path": decoded})
                    return
            finish({"status": "cancelled", "message": "No local folder URI returned"})
            return
        finish({"status": "cancelled"})

    sig_match = bus.add_signal_receiver(
        on_response,
        signal_name="Response",
        dbus_interface="org.freedesktop.portal.Request",
        bus_name="org.freedesktop.portal.Desktop",
        path_keyword="path",
    )

    def on_timeout() -> bool:
        try:
            req_obj = bus.get_object("org.freedesktop.portal.Desktop", state["handle_path"])
            dbus.Interface(req_obj, "org.freedesktop.portal.Request").Close()
        except Exception:
            pass
        finish({"status": "cancelled", "message": "Folder picker timed out"})
        return False

    timeout_id = GLib.timeout_add_seconds(max(1, timeout_sec), on_timeout)
    try:
        portal = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
        chooser = dbus.Interface(portal, "org.freedesktop.portal.FileChooser")
        options: dict[str, object] = {
            "handle_token": dbus.String(token),
            "directory": dbus.Boolean(True),
            "modal": dbus.Boolean(True),
            "multiple": dbus.Boolean(False),
        }
        if initial_path and os.path.isdir(initial_path):
            options["current_folder"] = dbus.ByteArray(os.fsencode(initial_path) + b"\x00")
        returned_path = chooser.OpenFile("", title, options)
        if returned_path:
            state["handle_path"] = str(returned_path)
        if not state["done"]:
            loop.run()
    finally:
        try:
            GLib.source_remove(timeout_id)
        except Exception:
            pass
        try:
            sig_match.remove()
        except Exception:
            pass

    return result or {"status": "cancelled"}


def main() -> int:
    try:
        payload = run_with_gio()
    except ImportError:
        payload = run_with_dbus_python()
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""

_MACOS_OSASCRIPT = r"""
on run argv
    set dlgTitle to item 1 of argv
    set initPath to item 2 of argv
    if initPath is not "" then
        set chosenFolder to choose folder with prompt dlgTitle default location (POSIX file initPath)
    else
        set chosenFolder to choose folder with prompt dlgTitle
    end if
    return POSIX path of chosenFolder
end run
"""

_WINDOWS_POWERSHELL = r"""
Add-Type -AssemblyName System.Windows.Forms | Out-Null
$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
$dlg.Description = $env:MIRRORMERE_PICKER_TITLE
$dlg.ShowNewFolderButton = $false
if ($env:MIRRORMERE_PICKER_INITIAL -and (Test-Path -LiteralPath $env:MIRRORMERE_PICKER_INITIAL -PathType Container)) {
    $dlg.SelectedPath = $env:MIRRORMERE_PICKER_INITIAL
}
$result = $dlg.ShowDialog()
if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dlg.SelectedPath) {
    Write-Output $dlg.SelectedPath
}
"""

_PORTAL_PYTHON_CAPABILITY_CACHE: dict[str, bool] = {}


class PickDirectoryRequest(BaseModel):
    """Optional parameters for launching a native OS folder chooser."""

    title: str | None = Field(default=None, max_length=200)
    initial_path: str | None = Field(default=None, max_length=4096)


class PickDirectoryResponse(BaseModel):
    """Result of invoking the native OS folder chooser."""

    status: Literal["selected", "cancelled", "unavailable"]
    path: str | None = None
    suggested_name: str | None = None
    backend: str | None = None
    message: str | None = None


class FsQuickLink(BaseModel):
    """Shortcut directory shown in the in-app folder browser sidebar."""

    label: str
    path: str


class FsDirectoryEntry(BaseModel):
    """Single subdirectory entry returned by the read-only folder browser."""

    name: str
    path: str
    is_dir: bool = True
    readable: bool
    has_children: bool


class BrowseDirectoryResponse(BaseModel):
    """Read-only directory listing for the in-app folder browser."""

    current_path: str
    parent_path: str | None
    home_path: str
    quick_links: list[FsQuickLink]
    entries: list[FsDirectoryEntry]
    native_picker_available: bool


class CreateDirectoryRequest(BaseModel):
    """Request payload for creating a new subfolder inside an existing directory."""

    parent_path: str = Field(..., min_length=1, max_length=2048)
    name: str = Field(..., min_length=1, max_length=255)


class CreateDirectoryResponse(BaseModel):
    """Response payload after creating a new subfolder."""

    path: str
    name: str
    parent_path: str


def suggest_library_name(folder_path: str | Path) -> str:
    """Derive a clean human-readable library name from a directory's basename."""
    path = Path(folder_path)
    raw_name = path.name.strip()
    if not raw_name:
        drive = path.drive.rstrip(":\\/")
        return drive or "Photo Library"

    tokens = [tok for tok in re.split(r"[\s_\-.]+", raw_name) if tok]
    if not tokens:
        return "Photo Library"

    formatted: list[str] = []
    for token in tokens:
        if any(ch.isupper() for ch in token):
            formatted.append(token)
        else:
            formatted.append(token.capitalize())
    return " ".join(formatted)


def _desktop_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Preserve Wayland/X11/D-Bus desktop session environment variables for child processes."""
    env = dict(os.environ if base_env is None else base_env)
    if sys.platform.startswith("linux"):
        runtime_dir = env.get("XDG_RUNTIME_DIR")
        if not runtime_dir and hasattr(os, "getuid"):
            candidate = Path(f"/run/user/{os.getuid()}")
            if candidate.is_dir():
                runtime_dir = str(candidate)
                env["XDG_RUNTIME_DIR"] = runtime_dir
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and runtime_dir:
            bus_sock = Path(runtime_dir) / "bus"
            if bus_sock.exists():
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_sock}"
    return env


def _has_linux_display(env: dict[str, str]) -> bool:
    return bool(env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"))


def _resolve_initial_dir(initial_path: str | None) -> Path | None:
    if not initial_path or not initial_path.strip():
        return None
    try:
        candidate = Path(initial_path.strip()).expanduser()
        if candidate.is_dir():
            return candidate.resolve()
        if candidate.parent.is_dir():
            return candidate.parent.resolve()
    except OSError:
        return None
    return None


def _find_portal_python(env: dict[str, str]) -> str | None:
    """Find a Python interpreter with PyGObject Gio or dbus+GLib for xdg-desktop-portal."""
    candidates: list[str] = []
    for raw in ("/usr/bin/python3", shutil.which("python3", path=env.get("PATH")), sys.executable):
        if raw and raw not in candidates and os.path.isfile(raw) and os.access(raw, os.X_OK):
            candidates.append(raw)

    probe_code = (
        "import gi; gi.require_version('Gio', '2.0'); "
        "from gi.repository import Gio, GLib"
    )
    fallback_code = "import dbus; from dbus.mainloop.glib import DBusGMainLoop; from gi.repository import GLib"

    for candidate in candidates:
        cached = _PORTAL_PYTHON_CAPABILITY_CACHE.get(candidate)
        if cached is True:
            return candidate
        if cached is False:
            continue
        ok = False
        for snippet in (probe_code, fallback_code):
            try:
                proc = subprocess.run(
                    [candidate, "-c", snippet],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if proc.returncode == 0:
                    ok = True
                    break
            except (OSError, subprocess.SubprocessError):
                continue
        _PORTAL_PYTHON_CAPABILITY_CACHE[candidate] = ok
        if ok:
            return candidate
    return None


def _portal_file_chooser_available(env: dict[str, str]) -> bool:
    """Return True if org.freedesktop.portal.FileChooser is active on the session bus."""
    if not _has_linux_display(env) or not env.get("DBUS_SESSION_BUS_ADDRESS"):
        return False
    if _find_portal_python(env) is None:
        return False

    busctl = shutil.which("busctl", path=env.get("PATH")) or (
        "/usr/bin/busctl" if os.access("/usr/bin/busctl", os.X_OK) else None
    )
    if busctl:
        try:
            proc = subprocess.run(
                [
                    busctl,
                    "--user",
                    "get-property",
                    "org.freedesktop.portal.Desktop",
                    "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.FileChooser",
                    "version",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    gdbus = shutil.which("gdbus", path=env.get("PATH")) or (
        "/usr/bin/gdbus" if os.access("/usr/bin/gdbus", os.X_OK) else None
    )
    if gdbus:
        try:
            proc = subprocess.run(
                [
                    gdbus,
                    "call",
                    "--session",
                    "--dest",
                    "org.freedesktop.portal.Desktop",
                    "--object-path",
                    "/org/freedesktop/portal/desktop",
                    "--method",
                    "org.freedesktop.DBus.Properties.Get",
                    "org.freedesktop.portal.FileChooser",
                    "version",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    portal_py = _find_portal_python(env)
    if portal_py:
        probe = (
            "import gi; gi.require_version('Gio', '2.0'); "
            "from gi.repository import Gio, GLib; "
            "b = Gio.bus_get_sync(Gio.BusType.SESSION, None); "
            "b.call_sync('org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop', "
            "'org.freedesktop.DBus.Properties', 'Get', "
            "GLib.Variant('(ss)', ('org.freedesktop.portal.FileChooser', 'version')), "
            "GLib.VariantType('(v)'), Gio.DBusCallFlags.NONE, 2000, None)"
        )
        try:
            proc = subprocess.run(
                [portal_py, "-c", probe],
                env=env,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def _available_linux_backends(env: dict[str, str]) -> list[str]:
    """Return ordered native folder picker backends available on this Linux session."""
    if not _has_linux_display(env):
        return []

    backends: list[str] = []
    if _portal_file_chooser_available(env):
        backends.append("xdg-desktop-portal")

    path_env = env.get("PATH")
    for binary in ("zenity", "kdialog", "yad", "qarma"):
        if shutil.which(binary, path=path_env):
            backends.append(binary)
    return backends


def detect_native_picker_backend(env: dict[str, str] | None = None) -> str | None:
    """Detect the best available native OS folder chooser without opening a dialog."""
    resolved_env = _desktop_env(env)
    platform = sys.platform

    if platform.startswith("linux"):
        backends = _available_linux_backends(resolved_env)
        return backends[0] if backends else None

    if platform == "darwin":
        if shutil.which("osascript", path=resolved_env.get("PATH")):
            return "osascript"
        return None

    if platform == "win32":
        for exe in ("pwsh", "powershell"):
            if shutil.which(exe, path=resolved_env.get("PATH")):
                return "powershell"
        return None

    return None


def _run_linux_portal_picker(
    *,
    title: str,
    initial_dir: Path | None,
    timeout_sec: float,
    env: dict[str, str],
) -> PickDirectoryResponse | None:
    portal_py = _find_portal_python(env)
    if not portal_py:
        return None

    try:
        proc = subprocess.run(
            [
                portal_py,
                "-c",
                _PORTAL_HELPER_SCRIPT,
                title,
                str(initial_dir) if initial_dir is not None else "",
                str(max(1, int(timeout_sec))),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec + 5.0,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PickDirectoryResponse(
            status="cancelled",
            backend="xdg-desktop-portal",
            message="Folder picker timed out",
        )
    except OSError:
        return None

    if proc.returncode != 0:
        return None

    raw_out = proc.stdout.strip()
    if not raw_out:
        return None
    try:
        data = json.loads(raw_out.splitlines()[-1])
    except json.JSONDecodeError:
        return None

    status = data.get("status")
    if status == "selected" and isinstance(data.get("path"), str) and data["path"].strip():
        chosen = str(Path(data["path"].strip()).expanduser().resolve())
        return PickDirectoryResponse(
            status="selected",
            path=chosen,
            suggested_name=suggest_library_name(chosen),
            backend="xdg-desktop-portal",
        )
    if status == "cancelled":
        return PickDirectoryResponse(
            status="cancelled",
            backend="xdg-desktop-portal",
            message=data.get("message") if isinstance(data.get("message"), str) else None,
        )
    return None


def _run_linux_cli_picker(
    backend: str,
    *,
    title: str,
    initial_dir: Path | None,
    timeout_sec: float,
    env: dict[str, str],
) -> PickDirectoryResponse | None:
    exe = shutil.which(backend, path=env.get("PATH"))
    if not exe:
        return None

    if backend == "zenity":
        cmd = [exe, "--file-selection", "--directory", f"--title={title}"]
        if initial_dir is not None:
            cmd.append(f"--filename={str(initial_dir).rstrip('/')}/")
        cancel_codes = {1, 5}
    elif backend == "kdialog":
        start_path = str(initial_dir if initial_dir is not None else Path.home())
        cmd = [exe, "--getexistingdirectory", start_path, "--title", title]
        cancel_codes = {1}
    elif backend == "yad":
        cmd = [exe, "--file", "--directory", f"--title={title}"]
        if initial_dir is not None:
            cmd.append(f"--filename={str(initial_dir).rstrip('/')}/")
        cancel_codes = {1, 252}
    elif backend == "qarma":
        cmd = [exe, "--file-selection", "--directory", f"--title={title}"]
        if initial_dir is not None:
            cmd.append(f"--filename={str(initial_dir).rstrip('/')}/")
        cancel_codes = {1, 5}
    else:
        return None

    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PickDirectoryResponse(
            status="cancelled",
            backend=backend,
            message="Folder picker timed out",
        )
    except OSError:
        return None

    if proc.returncode == 0:
        selected = proc.stdout.strip()
        if not selected:
            return PickDirectoryResponse(status="cancelled", backend=backend)
        resolved = str(Path(selected).expanduser().resolve())
        return PickDirectoryResponse(
            status="selected",
            path=resolved,
            suggested_name=suggest_library_name(resolved),
            backend=backend,
        )

    if proc.returncode in cancel_codes:
        return PickDirectoryResponse(status="cancelled", backend=backend)

    return None


def _run_macos_picker(
    *,
    title: str,
    initial_dir: Path | None,
    timeout_sec: float,
    env: dict[str, str],
) -> PickDirectoryResponse:
    exe = shutil.which("osascript", path=env.get("PATH"))
    if not exe:
        return PickDirectoryResponse(
            status="unavailable",
            message="osascript is not available",
        )
    try:
        proc = subprocess.run(
            [
                exe,
                "-e",
                _MACOS_OSASCRIPT,
                title,
                str(initial_dir) if initial_dir is not None else "",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PickDirectoryResponse(
            status="cancelled",
            backend="osascript",
            message="Folder picker timed out",
        )
    except OSError as exc:
        return PickDirectoryResponse(
            status="unavailable",
            backend="osascript",
            message=str(exc),
        )

    if proc.returncode == 0:
        selected = proc.stdout.strip()
        if not selected:
            return PickDirectoryResponse(status="cancelled", backend="osascript")
        resolved = str(Path(selected).expanduser().resolve())
        return PickDirectoryResponse(
            status="selected",
            path=resolved,
            suggested_name=suggest_library_name(resolved),
            backend="osascript",
        )

    stderr = proc.stderr.strip()
    if "-128" in stderr or "User canceled" in stderr:
        return PickDirectoryResponse(status="cancelled", backend="osascript")
    return PickDirectoryResponse(
        status="unavailable",
        backend="osascript",
        message=stderr or "Unable to open macOS folder picker",
    )


def _run_windows_picker(
    *,
    title: str,
    initial_dir: Path | None,
    timeout_sec: float,
    env: dict[str, str],
) -> PickDirectoryResponse:
    exe = shutil.which("pwsh", path=env.get("PATH")) or shutil.which(
        "powershell", path=env.get("PATH")
    )
    if not exe:
        return PickDirectoryResponse(
            status="unavailable",
            message="PowerShell is not available",
        )
    child_env = dict(env)
    child_env["MIRRORMERE_PICKER_TITLE"] = title
    child_env["MIRRORMERE_PICKER_INITIAL"] = str(initial_dir) if initial_dir is not None else ""
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOWS_POWERSHELL],
            env=child_env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PickDirectoryResponse(
            status="cancelled",
            backend="powershell",
            message="Folder picker timed out",
        )
    except OSError as exc:
        return PickDirectoryResponse(
            status="unavailable",
            backend="powershell",
            message=str(exc),
        )

    if proc.returncode == 0:
        selected = proc.stdout.strip()
        if not selected:
            return PickDirectoryResponse(status="cancelled", backend="powershell")
        resolved = str(Path(selected).expanduser().resolve())
        return PickDirectoryResponse(
            status="selected",
            path=resolved,
            suggested_name=suggest_library_name(resolved),
            backend="powershell",
        )
    return PickDirectoryResponse(
        status="unavailable",
        backend="powershell",
        message=proc.stderr.strip() or "Unable to open Windows folder picker",
    )


def pick_directory_native(
    *,
    title: str | None = None,
    initial_path: str | None = None,
    timeout_sec: float = DEFAULT_PICKER_TIMEOUT_SEC,
    env: dict[str, str] | None = None,
) -> PickDirectoryResponse:
    """Open the best available native OS folder chooser synchronously."""
    resolved_env = _desktop_env(env)
    resolved_title = (title or "").strip() or DEFAULT_PICKER_TITLE
    initial_dir = _resolve_initial_dir(initial_path)

    if sys.platform.startswith("linux"):
        backends = _available_linux_backends(resolved_env)
        for backend in backends:
            if backend == "xdg-desktop-portal":
                res = _run_linux_portal_picker(
                    title=resolved_title,
                    initial_dir=initial_dir,
                    timeout_sec=timeout_sec,
                    env=resolved_env,
                )
            else:
                res = _run_linux_cli_picker(
                    backend,
                    title=resolved_title,
                    initial_dir=initial_dir,
                    timeout_sec=timeout_sec,
                    env=resolved_env,
                )
            if res is not None:
                return res
        return PickDirectoryResponse(
            status="unavailable",
            message="No native Linux folder picker is available in this session",
        )

    if sys.platform == "darwin":
        return _run_macos_picker(
            title=resolved_title,
            initial_dir=initial_dir,
            timeout_sec=timeout_sec,
            env=resolved_env,
        )

    if sys.platform == "win32":
        return _run_windows_picker(
            title=resolved_title,
            initial_dir=initial_dir,
            timeout_sec=timeout_sec,
            env=resolved_env,
        )

    return PickDirectoryResponse(
        status="unavailable",
        message=f"Native folder picker is not supported on platform {sys.platform}",
    )


def _current_username() -> str | None:
    if hasattr(os, "getuid"):
        try:
            import pwd

            return pwd.getpwuid(os.getuid()).pw_name
        except Exception:
            pass
    return os.environ.get("USER") or os.environ.get("USERNAME")


def _discover_quick_links(home: Path) -> list[FsQuickLink]:
    """Build dynamic quick-access folder links without any hardcoded usernames or home paths."""
    links: list[FsQuickLink] = []
    seen: set[str] = set()

    def add_if_readable_dir(label: str, candidate: Path) -> None:
        try:
            if not candidate.is_dir():
                return
            resolved = candidate.resolve()
            if not os.access(resolved, os.R_OK | os.X_OK):
                return
            key = str(resolved)
            if key in seen:
                return
            seen.add(key)
            links.append(FsQuickLink(label=label, path=key))
        except OSError:
            return

    add_if_readable_dir("Home", home)

    # Common user photo & personal folders
    for label, rel_candidates in (
        ("Pictures", ("Pictures",)),
        ("Photos", ("Photos", "photos")),
        ("Desktop", ("Desktop",)),
        ("Documents", ("Documents",)),
        ("Downloads", ("Downloads",)),
    ):
        for rel in rel_candidates:
            candidate = home / rel
            if candidate.is_dir():
                add_if_readable_dir(label, candidate)
                break

    # Dynamically discovered mounted drives / removable media
    if sys.platform.startswith("linux"):
        user = _current_username()
        user_media_roots: list[Path] = []
        if user:
            user_media_roots.append(Path("/run/media") / user)
            user_media_roots.append(Path("/media") / user)

        for root in user_media_roots:
            try:
                if not root.is_dir():
                    continue
                with os.scandir(root) as it:
                    children = sorted(it, key=lambda e: e.name.casefold())
                for entry in children:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=True):
                            add_if_readable_dir(entry.name, Path(entry.path))
                    except OSError:
                        continue
            except OSError:
                continue

        for mount_parent in (Path("/media"), Path("/mnt")):
            try:
                if not mount_parent.is_dir():
                    continue
                with os.scandir(mount_parent) as it:
                    children = sorted(it, key=lambda e: e.name.casefold())
                for entry in children:
                    if entry.name.startswith(".") or (user and entry.name == user):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=True) and os.path.ismount(entry.path):
                            add_if_readable_dir(entry.name, Path(entry.path))
                    except OSError:
                        continue
            except OSError:
                continue

    elif sys.platform == "darwin":
        volumes = Path("/Volumes")
        try:
            if volumes.is_dir():
                root_resolved = Path("/").resolve()
                with os.scandir(volumes) as it:
                    children = sorted(it, key=lambda e: e.name.casefold())
                for entry in children:
                    if entry.name.startswith("."):
                        continue
                    try:
                        child = Path(entry.path)
                        if child.is_dir() and child.resolve() != root_resolved:
                            add_if_readable_dir(entry.name, child)
                    except OSError:
                        continue
        except OSError:
            pass

    elif sys.platform == "win32":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:\\")
            if drive.exists():
                add_if_readable_dir(f"{letter}:", drive)

    return links


_MAX_CHILD_SCAN_ENTRIES = 256


def _inspect_child_dir(path: str, *, show_hidden: bool) -> tuple[bool, bool]:
    """Return (readable, has_children) for a subdirectory strictly read-only.

    Uses zero-stat `d_type` checks (`follow_symlinks=False`) first and bounds scan
    count so huge flat photo folders on SMB/NFS/HDD mounts never stall directory browsing.
    """
    try:
        with os.scandir(path) as it:
            scanned = 0
            for sub in it:
                if not show_hidden and sub.name.startswith("."):
                    continue
                scanned += 1
                try:
                    if sub.is_dir(follow_symlinks=False):
                        return True, True
                    if sub.is_symlink() and sub.is_dir(follow_symlinks=True):
                        return True, True
                except OSError:
                    continue
                if scanned >= _MAX_CHILD_SCAN_ENTRIES:
                    break
        return True, False
    except OSError:
        return False, False


def _browse_directory_sync(
    raw_path: str | None,
    *,
    show_hidden: bool,
) -> BrowseDirectoryResponse:
    home = Path.home().resolve()
    if raw_path is None or not raw_path.strip():
        target = home
    else:
        expanded = Path(raw_path.strip()).expanduser()
        if not expanded.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Directory not found: {raw_path}",
            )
        if not expanded.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Path is not a directory: {raw_path}",
            )
        target = expanded.resolve()

    try:
        with os.scandir(target) as it:
            raw_entries = list(it)
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=f"Directory is not readable: {target}",
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to read directory {target}: {exc}",
        ) from exc

    dirs: list[tuple[str, str]] = []
    for entry in raw_entries:
        if not show_hidden and entry.name.startswith("."):
            continue
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        dirs.append((entry.name, entry.path))

    dirs.sort(key=lambda item: (item[0].casefold(), item[0]))

    if len(dirs) > 4:
        max_workers = min(8, len(dirs))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            inspected = list(
                pool.map(
                    lambda item: _inspect_child_dir(item[1], show_hidden=show_hidden),
                    dirs,
                )
            )
    else:
        inspected = [
            _inspect_child_dir(full_path, show_hidden=show_hidden) for _, full_path in dirs
        ]

    entries: list[FsDirectoryEntry] = [
        FsDirectoryEntry(
            name=name,
            path=full_path,
            is_dir=True,
            readable=readable,
            has_children=has_children,
        )
        for (name, full_path), (readable, has_children) in zip(dirs, inspected, strict=True)
    ]

    parent_path = str(target.parent) if target.parent != target else None
    quick_links = _discover_quick_links(home)
    native_available = detect_native_picker_backend() is not None

    return BrowseDirectoryResponse(
        current_path=str(target),
        parent_path=parent_path,
        home_path=str(home),
        quick_links=quick_links,
        entries=entries,
        native_picker_available=native_available,
    )


def _normalize_picker_result(raw: Any) -> PickDirectoryResponse:
    if isinstance(raw, PickDirectoryResponse):
        resp = raw
    elif isinstance(raw, dict):
        resp = PickDirectoryResponse.model_validate(raw)
    else:
        raise HTTPException(
            status_code=500,
            detail="Invalid response from native folder picker",
        )

    if resp.status == "selected" and resp.path and not resp.suggested_name:
        return resp.model_copy(update={"suggested_name": suggest_library_name(resp.path)})
    return resp


@router.post("/pick-directory", response_model=PickDirectoryResponse)
async def pick_directory_endpoint(
    request: Request,
    payload: PickDirectoryRequest | None = None,
) -> PickDirectoryResponse:
    """Launch the native OS folder chooser in a worker thread without blocking FastAPI."""
    req_title = payload.title if payload is not None else None
    req_initial = payload.initial_path if payload is not None else None

    injected: Callable[..., Any] | None = getattr(
        request.app.state, "native_folder_picker", None
    )
    if injected is not None:
        if inspect.iscoroutinefunction(injected):
            raw = await injected(title=req_title, initial_path=req_initial)
        else:
            raw = await asyncio.to_thread(injected, title=req_title, initial_path=req_initial)
        return _normalize_picker_result(raw)

    return await asyncio.to_thread(
        pick_directory_native,
        title=req_title,
        initial_path=req_initial,
        timeout_sec=DEFAULT_PICKER_TIMEOUT_SEC,
    )


@router.get("/browse", response_model=BrowseDirectoryResponse)
async def browse_directory_endpoint(
    path: str | None = Query(default=None),
    show_hidden: bool = Query(default=False),
) -> BrowseDirectoryResponse:
    """List subdirectories read-only for the in-app directory browser fallback."""
    return await asyncio.to_thread(
        _browse_directory_sync,
        path,
        show_hidden=show_hidden,
    )


def _create_directory_sync(parent_path_raw: str, name_raw: str) -> CreateDirectoryResponse:
    parent_str = parent_path_raw.strip()
    if not parent_str or "\x00" in parent_str:
        raise HTTPException(status_code=400, detail="Invalid parent directory path")

    name = name_raw.strip()
    if (
        not name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or any(ord(ch) < 32 for ch in name)
    ):
        raise HTTPException(
            status_code=400,
            detail="Folder name must be a single valid folder name without slashes",
        )

    expanded = Path(parent_str).expanduser()
    if not expanded.exists():
        raise HTTPException(status_code=404, detail=f"Parent directory not found: {parent_str}")
    if not expanded.is_dir():
        raise HTTPException(status_code=400, detail=f"Parent path is not a directory: {parent_str}")
    parent_resolved = expanded.resolve()

    target = parent_resolved / name
    if target.resolve(strict=False).parent != parent_resolved:
        raise HTTPException(status_code=400, detail="Invalid folder name")

    if target.exists() or target.is_symlink():
        raise HTTPException(
            status_code=409,
            detail=f"A folder or file named {name!r} already exists here",
        )

    try:
        target.mkdir(exist_ok=False)
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied creating folder in {parent_resolved}",
        ) from exc
    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"A folder or file named {name!r} already exists here",
        ) from exc
    except OSError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Could not create folder {name!r}: {exc}",
        ) from exc

    return CreateDirectoryResponse(
        path=str(target),
        name=target.name,
        parent_path=str(parent_resolved),
    )


@router.post("/mkdir", response_model=CreateDirectoryResponse)
async def create_directory_endpoint(
    payload: CreateDirectoryRequest,
) -> CreateDirectoryResponse:
    """Create a single new subfolder inside an existing directory for library/export setup."""
    return await asyncio.to_thread(
        _create_directory_sync,
        payload.parent_path,
        payload.name,
    )
