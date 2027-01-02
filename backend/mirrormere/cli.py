"""Typer CLI entrypoint (`mirrormere`) for server, worker, launcher, scanning, and headless control."""

from __future__ import annotations

import contextlib
import importlib.util
import ipaddress
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

import httpx
import typer
import uvicorn

from mirrormere import APP_NAME, __version__
from mirrormere.api.app import create_app
from mirrormere.api.security import validate_bind_host
from mirrormere.config import BootstrapConfig, load_bootstrap_config
from mirrormere.db.connection import Database
from mirrormere.db.geonames import get_geonames_status
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    BookExportRequest,
    LibraryCreate,
    StaticGalleryExportRequest,
    XmpExportRequest,
)
from mirrormere.ops.backup import (
    RestoreLockError,
    create_online_backup,
    restore_backup_archive,
    verify_catalog_health,
)
from mirrormere.resources import (
    get_desktop_template_path,
    get_geonames_builder_path,
    get_logo_svg_path,
)
from mirrormere.secrets import ensure_or_rotate_bearer_token, mask_secret_hint

app = typer.Typer(
    name="mirrormere",
    help="Mirrormere — local-first, AI-assisted photo library manager.",
    no_args_is_help=True,
)
models_app = typer.Typer(
    name="models",
    help="Manage optional local AI models with SHA-256 verification.",
    no_args_is_help=True,
)
app.add_typer(models_app, name="models")


def _open_migrated_db(config: BootstrapConfig) -> Database:
    config.ensure_directories()
    db = Database(config.catalog_db_path)
    db.migrate(backups_dir=config.backups_dir)
    return db


def _is_api_healthy(url: str, *, timeout: float = 1.0) -> bool:
    try:
        resp = httpx.get(f"{url.rstrip('/')}/api/bootstrap", timeout=timeout)
        return resp.status_code == 200
    except Exception:
        return False


def _append_open_log(log_path: Path, message: str) -> None:
    """Append a timestamped diagnostic entry to the launcher log without failing."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {message}\n")
    except OSError:
        pass


def _notify_desktop_error(title: str, body: str) -> None:
    """Emit a best-effort desktop notification when launched outside an interactive terminal."""
    if sys.stderr.isatty():
        return
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return
    notifier = shutil.which("notify-send")
    if not notifier:
        return
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [notifier, "-u", "critical", "-a", APP_NAME, title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def _find_omarchy_webapp_launcher() -> str | None:
    """Locate Omarchy's webapp launcher even under minimal desktop launcher PATHs."""
    found = shutil.which("omarchy-launch-webapp")
    if found:
        return found
    for candidate in (
        Path("/usr/share/omarchy/bin/omarchy-launch-webapp"),
        Path("/usr/local/share/omarchy/bin/omarchy-launch-webapp"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _find_chromium_binary() -> str | None:
    """Locate Chromium/Chrome/Vivaldi/Brave/Edge across Linux, macOS, and Windows for --app= launches."""
    for name in (
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "vivaldi",
        "vivaldi-stable",
        "brave",
        "brave-browser",
        "msedge",
        "microsoft-edge",
    ):
        found = shutil.which(name)
        if found:
            return found

    system = platform.system()
    if system == "Darwin":
        for mac_path in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Vivaldi.app/Contents/MacOS/Vivaldi",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ):
            if Path(mac_path).is_file():
                return mac_path
    elif system == "Windows":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if not base:
                continue
            for rel in (
                r"Google\Chrome\Application\chrome.exe",
                r"Microsoft\Edge\Application\msedge.exe",
                r"Chromium\Application\chrome.exe",
                r"Vivaldi\Application\vivaldi.exe",
            ):
                candidate = Path(base) / rel
                if candidate.is_file():
                    return str(candidate)
    return None


def _launch_app_window(url: str, *, log_path: Path | None = None) -> str:
    """Launch Mirrormere UI using Omarchy webapp launcher, browser --app=, or webbrowser fallback."""
    omarchy_launcher = _find_omarchy_webapp_launcher()
    if omarchy_launcher:
        env = os.environ.copy()
        launcher_dir = str(Path(omarchy_launcher).resolve().parent)
        path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        if launcher_dir not in path_parts:
            env["PATH"] = os.pathsep.join([launcher_dir, *path_parts])

        log_fh = log_path.open("ab") if log_path is not None else None
        try:
            subprocess.Popen(
                [omarchy_launcher, url],
                env=env,
                stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
                start_new_session=True,
            )
        finally:
            if log_fh is not None:
                log_fh.close()
        return "omarchy-launch-webapp"

    chromium = _find_chromium_binary()
    if chromium:
        log_fh = log_path.open("ab") if log_path is not None else None
        try:
            subprocess.Popen(
                [chromium, f"--app={url}", "--class=Mirrormere"],
                stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
                start_new_session=True,
            )
        finally:
            if log_fh is not None:
                log_fh.close()
        return chromium

    webbrowser.open(url)
    return "webbrowser"


def _resolve_cli_command() -> list[str]:
    """Resolve the command prefix to spawn sibling `mirrormere` subprocesses cleanly."""
    venv_bin = Path(sys.executable).parent / "mirrormere"
    if venv_bin.is_file() and os.access(venv_bin, os.X_OK):
        return [str(venv_bin)]
    exe = shutil.which("mirrormere")
    if exe:
        return [exe]
    return [sys.executable, "-m", "mirrormere.cli"]


def _acquire_worker_lock(config: BootstrapConfig) -> int | None:
    """Acquire an exclusive non-blocking lock for the background worker; returns fd or None if active."""
    if fcntl is None:
        return -1
    config.ensure_directories()
    lock_path = config.data_dir / "worker.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    return fd


def _release_worker_lock(fd: int | None) -> None:
    """Release a worker advisory lock acquired by `_acquire_worker_lock`."""
    if fd is None or fd < 0:
        return
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _is_worker_running(config: BootstrapConfig) -> bool:
    """Return True if another `mirrormere worker` process holds the data_dir worker lock."""
    if fcntl is None:
        return False
    lock_path = config.data_dir / "worker.lock"
    if not lock_path.exists():
        return False
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _load_build_geonames_module():
    script_path = get_geonames_builder_path()
    if script_path is None or not script_path.is_file():
        raise FileNotFoundError(
            "GeoNames builder script (scripts/build-geonames.py) not found."
        )
    spec = importlib.util.spec_from_file_location("mirrormere_build_geonames", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load GeoNames builder from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _should_use_keyring() -> bool:
    """Use OS keyring in normal CLI usage; stay isolated in data_dir under pytest or explicit opt-out."""
    if os.environ.get("MIRRORMERE_DISABLE_KEYRING", "").strip().lower() in ("1", "true", "yes"):
        return False
    return not os.environ.get("PYTEST_CURRENT_TEST")


def _detect_tailscale_ipv4() -> str:
    """Detect this host's primary Tailscale IPv4 address via `tailscale ip -4`."""
    try:
        proc = subprocess.run(
            ["tailscale", "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Tailscale CLI ('tailscale') was not found on PATH. "
            "Install and connect Tailscale, or pass --host with --allow-remote."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            "Timed out querying Tailscale (`tailscale ip -4`). Verify tailscaled is running."
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"Failed to invoke `tailscale ip -4`: {exc}") from exc

    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()
        detail = f": {err_msg}" if err_msg else ""
        raise RuntimeError(
            f"Tailscale is not running or not connected (`tailscale ip -4` exited {proc.returncode}{detail}). "
            "Run `tailscale up` first."
        )

    candidates = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if not candidates:
        raise RuntimeError(
            "Tailscale returned no IPv4 address (`tailscale ip -4` was empty). "
            "Run `tailscale up` first."
        )

    first_ip = candidates[0]
    try:
        ipaddress.IPv4Address(first_ip)
    except ValueError as exc:
        raise RuntimeError(f"Invalid IPv4 returned by `tailscale ip -4`: {first_ip!r}") from exc
    return first_ip


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to 8742)."),
    allow_remote: bool = typer.Option(
        False,
        "--allow-remote",
        help="Explicit opt-in to bind a non-loopback address (requires bearer token).",
    ),
    bind_tailscale: bool = typer.Option(
        False,
        "--bind-tailscale",
        help="Auto-detect Tailscale IPv4, enable bearer token auth, and bind for mobile companion access.",
    ),
    bearer_token: str | None = typer.Option(
        None,
        "--bearer-token",
        envvar="MIRRORMERE_BEARER_TOKEN",
        help="Bearer token required when --allow-remote is enabled.",
    ),
    public_hosts: str | None = typer.Option(
        None,
        "--public-hosts",
        envvar="MIRRORMERE_PUBLIC_HOSTS",
        help="Comma-separated public hostnames allowed through reverse proxy (e.g. mirrormere.app,www.mirrormere.app).",
    ),
    read_only: bool = typer.Option(
        False,
        "--read-only",
        envvar="MIRRORMERE_READ_ONLY",
        help="Run in read-only standby replica mode (blocks mutating endpoints).",
    ),
) -> None:
    """Run the Mirrormere FastAPI server (strictly loopback by default)."""
    config = load_bootstrap_config()
    bind_port = port if port is not None else config.port
    effective_allow_remote = allow_remote
    effective_bearer_token = bearer_token
    parsed_public_hosts = [h.strip() for h in (public_hosts or "").split(",") if h.strip()]

    if bind_tailscale:
        if host is not None:
            bind_host = host
        else:
            try:
                bind_host = _detect_tailscale_ipv4()
            except RuntimeError as exc:
                typer.secho(f"Tailscale error: {exc}", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=1) from exc
        effective_allow_remote = True
        if not effective_bearer_token:
            config.ensure_directories()
            effective_bearer_token = ensure_or_rotate_bearer_token(
                rotate=False,
                data_dir=config.data_dir,
                use_keyring=_should_use_keyring(),
            )
        typer.echo(
            f"Tailscale companion mode enabled on http://{bind_host}:{bind_port} "
            f"(bearer token {mask_secret_hint(effective_bearer_token)}; run `mirrormere token` to view/rotate)"
        )
    else:
        bind_host = host if host is not None else config.bind_host

    # Allow 0.0.0.0 / non-loopback bind when --allow-remote + either --bearer-token OR --public-hosts (Passkey/MFA auth)
    if effective_allow_remote and parsed_public_hosts and not effective_bearer_token:
        pass
    else:
        try:
            validate_bind_host(
                bind_host,
                allow_remote=effective_allow_remote,
                bearer_token=effective_bearer_token,
            )
        except ValueError as exc:
            typer.secho(f"Security error: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

    extra_hosts_list: list[str] = list(parsed_public_hosts)
    if effective_allow_remote and bind_host not in ("0.0.0.0", "::"):
        extra_hosts_list.append(bind_host)
    fastapi_app = create_app(
        config=config,
        allowed_ports=(bind_port, 5173),
        extra_allowed_hosts=tuple(dict.fromkeys(extra_hosts_list)),
        allow_test_hosts=False,
        bearer_token=effective_bearer_token if (effective_allow_remote and effective_bearer_token) else None,
        read_only_mode=read_only,
    )
    uvicorn.run(fastapi_app, host=bind_host, port=bind_port, log_level="info")


@app.command()
def worker() -> None:
    """Run the background ingestion, proxy, GeoNames, and local VLM worker supervisor."""
    config = load_bootstrap_config()
    lock_fd = _acquire_worker_lock(config)
    if lock_fd is None:
        typer.echo("Mirrormere worker is already running; skipping duplicate instance.")
        return

    db: Database | None = None
    supervisor: Any | None = None
    try:
        db = _open_migrated_db(config)
        try:
            from mirrormere.worker.supervisor import WorkerSupervisor
        except ImportError as exc:
            typer.secho(
                f"Background worker module is not available: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1) from exc

        supervisor = WorkerSupervisor(db, config)
        try:
            if hasattr(supervisor, "run_forever"):
                supervisor.run_forever()
            elif hasattr(supervisor, "run"):
                supervisor.run()
            else:
                supervisor.start()
        except KeyboardInterrupt:
            pass
    finally:
        if supervisor is not None and hasattr(supervisor, "stop"):
            supervisor.stop()
        if db is not None:
            db.close()
        _release_worker_lock(lock_fd)


@app.command(name="open")
def open_app(
    port: int | None = typer.Option(None, "--port", help="API port (defaults to 8742)."),
    host: str = typer.Option("127.0.0.1", "--host", help="Loopback host (default 127.0.0.1)."),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Ensure API and worker are running without launching a window.",
    ),
    wait_seconds: float = typer.Option(
        15.0,
        "--wait-seconds",
        help="Maximum seconds to wait for API readiness.",
    ),
) -> None:
    """Ensure API + worker are running locally and open Mirrormere in an app window."""
    config = load_bootstrap_config()
    target_port = port if port is not None else config.port
    url = f"http://{host}:{target_port}"

    try:
        validate_bind_host(host)
    except ValueError as exc:
        typer.secho(f"Security error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    config.ensure_directories()
    logs_dir = config.data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    open_log = logs_dir / "open.log"

    if not _is_api_healthy(url, timeout=1.0):
        # Migrate synchronously once before spawning daemons to eliminate startup lock contention.
        try:
            db = _open_migrated_db(config)
            db.close()
        except Exception as exc:
            msg = f"Failed to initialize Mirrormere catalog database: {exc}"
            _append_open_log(open_log, msg)
            _notify_desktop_error("Mirrormere failed to start", msg)
            typer.secho(msg, fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        cli_cmd = _resolve_cli_command()
        _append_open_log(open_log, f"Starting API and worker via {cli_cmd} for {url}")

        api_log = (logs_dir / "api.log").open("ab")
        worker_log = (logs_dir / "worker.log").open("ab")
        try:
            api_proc = subprocess.Popen(
                [*cli_cmd, "serve", "--host", host, "--port", str(target_port)],
                stdout=api_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            with contextlib.suppress(OSError):
                (config.data_dir / "api.pid").write_text(f"{api_proc.pid}\n", encoding="utf-8")
            if not _is_worker_running(config):
                subprocess.Popen(
                    [*cli_cmd, "worker"],
                    stdout=worker_log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            else:
                _append_open_log(open_log, "Background worker already running; reusing existing instance.")
        finally:
            api_log.close()
            worker_log.close()

        deadline = time.monotonic() + wait_seconds
        ready = False
        exited_code: int | None = None
        while time.monotonic() < deadline:
            if _is_api_healthy(url, timeout=0.5):
                ready = True
                break
            poll_rc = api_proc.poll()
            if poll_rc is not None:
                exited_code = poll_rc
                break
            time.sleep(0.25)

        if not ready:
            if exited_code is not None:
                msg = (
                    f"Mirrormere API exited early with code {exited_code} "
                    f"(check {logs_dir / 'api.log'})"
                )
            else:
                msg = (
                    f"Timed out waiting for Mirrormere API at {url}/api/bootstrap "
                    f"(check {logs_dir / 'api.log'})"
                )
            _append_open_log(open_log, msg)
            _notify_desktop_error("Mirrormere failed to start", msg)
            typer.secho(msg, fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)

    if no_browser:
        _append_open_log(open_log, f"Mirrormere ready at {url} (--no-browser)")
        typer.echo(f"Mirrormere is ready at {url}")
        return

    launcher = _launch_app_window(url, log_path=open_log)
    _append_open_log(open_log, f"Opened {APP_NAME} at {url} via {launcher}")
    typer.echo(f"Opened {APP_NAME} at {url} via {launcher}")


@app.command()
def scan(
    path: Annotated[Path, typer.Argument(help="Read-only photo library directory to scan.")],
    name: Annotated[str | None, typer.Option("--name", help="Display name for the library.")] = None,
    sync: Annotated[
        bool,
        typer.Option("--sync", help="Run reconciliation + fast ingest synchronously in-process."),
    ] = False,
) -> None:
    """Register (if needed) and scan a photo library directory strictly read-only."""
    expanded = path.expanduser()
    if not expanded.exists() or not expanded.is_dir():
        typer.secho(f"Directory does not exist: {path}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    resolved = expanded.resolve()
    if not os.access(resolved, os.R_OK | os.X_OK):
        typer.secho(f"Directory is not readable: {resolved}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.write_tx() as conn:
            existing_libs = libs_q.list_libraries(conn)
            lib = next((item for item in existing_libs if item.root_path == str(resolved)), None)
            if lib is None:
                lib_name = (name or resolved.name or "Photos").strip()
                lib = libs_q.create_library(
                    conn,
                    LibraryCreate(name=lib_name, root_path=str(resolved)),
                )
                typer.echo(f"Registered read-only library #{lib.id}: {lib.name} ({lib.root_path})")
            else:
                typer.echo(f"Using existing library #{lib.id}: {lib.name} ({lib.root_path})")

            if not sync:
                job_id, created = jobs_q.enqueue_job(
                    conn,
                    lane="ingest_fast",
                    job_type="scan_dir",
                    dedupe_key=f"scan_dir:{lib.id}",
                    priority=10,
                    payload={"library_id": lib.id, "trigger_source": "manual"},
                )
                typer.echo(
                    f"Enqueued scan_dir job #{job_id} (created={created}) for library #{lib.id}"
                )
                return

        # Synchronous in-process reconcile + fast ingest
        try:
            from mirrormere.worker.handlers.scanner import reconcile_library
        except ImportError as exc:
            typer.secho(
                f"Worker scanner module is not available for --sync: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1) from exc

        result = reconcile_library(db, lib.id, trigger_source="manual")
        typer.echo(f"Reconciled library #{lib.id}: {result}")

        try:
            from mirrormere.worker import run_worker_once

            processed = 0
            while True:
                batch = run_worker_once(db, config, lanes=("ingest_fast",))
                processed += batch
                if batch == 0:
                    break
            typer.echo(f"Processed {processed} fast-ingest jobs synchronously.")
        except ImportError:
            pass
    finally:
        db.close()


@app.command()
def status(
    as_json: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
) -> None:
    """Display library catalog, pipeline lanes, GeoNames, and offline mode status."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            libs = libs_q.list_libraries(conn)
            pipeline_status = jobs_q.get_pipeline_status(conn)
            settings_version = settings_q.get_settings_version(conn)
            offline_mode = settings_q.is_offline_mode(conn)
            total_assets = int(
                conn.execute(
                    "SELECT COUNT(*) FROM assets WHERE status = 'active' AND primary_asset_id IS NULL"
                ).fetchone()[0]
            )
        geonames = get_geonames_status(config.geonames_db_path)

        payload: dict[str, Any] = {
            "app_name": APP_NAME,
            "version": __version__,
            "data_dir": str(config.data_dir),
            "cache_dir": str(config.cache_dir),
            "settings_version": settings_version,
            "offline_mode": offline_mode,
            "total_assets": total_assets,
            "libraries": [lib.model_dump() for lib in libs],
            "pipeline": pipeline_status.model_dump(),
            "geonames": geonames.model_dump(),
        }

        if as_json:
            typer.echo(json.dumps(payload, indent=2))
            return

        typer.echo(f"{APP_NAME} v{__version__}")
        typer.echo(f"  Data dir:       {config.data_dir}")
        typer.echo(f"  Offline mode:   {'ON' if offline_mode else 'OFF'} (settings v{settings_version})")
        typer.echo(f"  Libraries:      {len(libs)} ({total_assets} active assets)")
        for lib in libs:
            avail = "available" if lib.is_available else "UNAVAILABLE"
            typer.echo(f"    - [{lib.id}] {lib.name}: {lib.root_path} ({lib.asset_count} assets, {avail})")
        typer.echo(
            f"  Jobs:           queued={pipeline_status.counts.queued} "
            f"running={pipeline_status.counts.running} "
            f"succeeded={pipeline_status.counts.succeeded} "
            f"failed={pipeline_status.counts.failed} "
            f"dead_letter={pipeline_status.counts.dead_letter}"
        )
        typer.echo("  Lanes:")
        for lane in pipeline_status.lanes:
            typer.echo(
                f"    - {lane.lane:<12} state={lane.state:<22} "
                f"circuit={lane.circuit_state:<9} conc={lane.concurrency_limit} "
                f"queued={lane.queued} running={lane.running}"
            )
        typer.echo(
            f"  GeoNames:       installed={geonames.installed} "
            f"places={geonames.place_count} landmarks={geonames.has_landmarks}"
        )
    finally:
        db.close()


@app.command()
def search(
    query: Annotated[
        str,
        typer.Argument(help="Search query text (natural language or keywords)."),
    ] = "",
    mode: Annotated[
        str,
        typer.Option("--mode", help="Search mode: hybrid, keyword, or semantic."),
    ] = "hybrid",
    year_min: Annotated[
        int | None,
        typer.Option("--year-min", help="Minimum capture year."),
    ] = None,
    year_max: Annotated[
        int | None,
        typer.Option("--year-max", help="Maximum capture year."),
    ] = None,
    country: Annotated[
        str | None,
        typer.Option("--country", help="Filter by country name or ISO code."),
    ] = None,
    min_rating: Annotated[
        int | None,
        typer.Option("--min-rating", help="Minimum star rating (0-5)."),
    ] = None,
    person_id: Annotated[
        list[int] | None,
        typer.Option(
            "--person-id",
            help="Filter to photos containing this person ID (repeatable for AND).",
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum number of results to return."),
    ] = 20,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Run hybrid semantic + keyword + structured facet search against the local catalog."""
    cleaned_mode = mode.strip().lower()
    if cleaned_mode not in ("hybrid", "keyword", "semantic"):
        typer.secho(
            "Invalid --mode. Choose one of: hybrid, keyword, semantic.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    query_vector: bytes | None = None
    cleaned_q = query.strip()
    if cleaned_q and cleaned_mode in ("hybrid", "semantic"):
        try:
            from mirrormere.worker.handlers.embeddings import embed_query_text

            query_vector = embed_query_text(cleaned_q)
        except Exception:
            query_vector = None

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            result = search_q.hybrid_search(
                conn,
                q=cleaned_q or None,
                mode=cleaned_mode,
                query_vector=query_vector,
                year_min=year_min,
                year_max=year_max,
                country=country,
                min_rating=min_rating,
                person_ids=person_id if person_id else None,
                limit=limit,
            )

        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return

        typer.echo(
            f"Search ({result.mode}): {result.total_count} match(es) in {result.query_ms:.2f}ms"
        )
        for item in result.items:
            loc = f" [{item.location_short}]" if item.location_short else ""
            stars = f" {'★' * item.rating}" if item.rating else ""
            typer.echo(
                f"  #{item.id:<6} {item.captured_at[:10]}  {item.filename}{loc}{stars}  "
                f"(score={item.score:.4f})"
            )
    finally:
        db.close()


@app.command()
def people(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Display named people, unnamed face clusters, and face indexing statistics."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            overview = faces_q.list_people_overview(conn)

        if as_json:
            typer.echo(overview.model_dump_json(indent=2))
            return

        st = overview.stats
        typer.echo(
            f"People: {st.named_people} named, {st.unnamed_clusters} unnamed clusters "
            f"(faces={st.total_faces}, assigned={st.assigned_faces}, suggested={st.suggested_faces})"
        )
        if overview.people:
            typer.echo("  Named People:")
            for p in overview.people:
                sugg = f", {p.suggestion_count} suggestions" if p.suggestion_count else ""
                typer.echo(
                    f"    - [{p.id}] {p.name}: {p.asset_count} photo(s), {p.face_count} face(s){sugg}"
                )
        if overview.clusters:
            typer.echo("  Unnamed Clusters:")
            for c in overview.clusters:
                hint = (
                    f" (suggested: {c.suggested_person_name})"
                    if c.suggested_person_name
                    else ""
                )
                typer.echo(f"    - Cluster #{c.id}: {c.face_count} face(s){hint}")
    finally:
        db.close()


@app.command(name="export-xmp")
def export_xmp(
    asset_ids: Annotated[
        list[int],
        typer.Argument(help="One or more asset IDs to export XMP sidecars for."),
    ],
    mode: Annotated[
        str,
        typer.Option("--mode", help="Export mode: export_bundle (default) or sidecar_tree."),
    ] = "export_bundle",
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Destination directory for exported sidecars/bundles."),
    ] = None,
    naming: Annotated[
        str,
        typer.Option("--naming", help="Sidecar naming style: standard_stem or darktable_ext."),
    ] = "standard_stem",
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Export standards-compliant Lightroom/Darktable/DxO XMP sidecars non-destructively."""
    cleaned_mode = mode.strip().lower()
    if cleaned_mode not in ("export_bundle", "sidecar_tree"):
        typer.secho(
            "CLI export-xmp supports --mode export_bundle or sidecar_tree "
            "(in_place requires explicit confirmation in the UI).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    cleaned_naming = naming.strip().lower()
    if cleaned_naming not in ("standard_stem", "darktable_ext"):
        typer.secho(
            "Invalid --naming. Choose standard_stem or darktable_ext.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        from mirrormere.worker.handlers.xmp_exporter import export_xmp_assets
    except ImportError as exc:
        typer.secho(f"XMP exporter unavailable: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        req = XmpExportRequest(
            asset_ids=asset_ids,
            mode=cleaned_mode,  # type: ignore[arg-type]
            output_dir=str(output.expanduser().resolve()) if output is not None else None,
            naming_style=cleaned_naming,  # type: ignore[arg-type]
        )
        result = export_xmp_assets(db, config, req)
        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return

        typer.echo(f"Exported {result.exported_count} XMP sidecar(s) to {result.output_dir}")
        for fpath in result.files:
            typer.echo(f"  - {fpath}")
        if result.skipped_foreign:
            typer.echo(f"Skipped {len(result.skipped_foreign)} foreign XMP file(s).")
    finally:
        db.close()


@app.command()
def spend(
    limit: Annotated[
        int,
        typer.Option("--limit", help="Maximum recent ledger entries to display."),
    ] = 50,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Show current calendar-month opt-in cloud AI spend summary and usage ledger."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            summary = edits_q.get_cloud_spend_summary(conn, limit=limit)

        if as_json:
            typer.echo(summary.model_dump_json(indent=2))
            return

        typer.echo(
            f"Cloud AI Spend ({summary.month_utc}): "
            f"${summary.monthly_spent_usd:.4f} / ${summary.monthly_budget_usd:.2f} "
            f"(calls={summary.total_calls}, blocked={summary.blocked_calls})"
        )
        for entry in summary.entries:
            typer.echo(
                f"  - [{entry.created_at[:19]}] {entry.operation_type} ({entry.model_id}) "
                f"status={entry.status} cost=${entry.estimated_cost_usd:.4f} "
                f"tokens={entry.input_tokens}/{entry.output_tokens}"
            )
    finally:
        db.close()


@app.command()
def backup(
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Destination backup directory (defaults to DATA_DIR/backups)."),
    ] = None,
    full: Annotated[
        bool,
        typer.Option(
            "--full",
            help="Create a full .tar.zst bundle (catalog.db + variants/ + sidecars/ + luts/ + bootstrap.toml).",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Create an online VACUUM INTO + zstd catalog backup (or full archive with --full)."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            keep_daily_raw = settings_q.get_setting(conn, "backup_keep_daily", "7")
            keep_weekly_raw = settings_q.get_setting(conn, "backup_keep_weekly", "4")
        try:
            keep_daily = max(1, int(keep_daily_raw or 7))
        except ValueError:
            keep_daily = 7
        try:
            keep_weekly = max(1, int(keep_weekly_raw or 4))
        except ValueError:
            keep_weekly = 4

        result = create_online_backup(
            db,
            config,
            output_dir=output.expanduser().resolve() if output is not None else None,
            keep_daily=keep_daily,
            keep_weekly=keep_weekly,
            full=full,
        )
        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return

        typer.echo(
            f"Backup created: {result.backup_path} "
            f"({result.compressed_bytes:,} B compressed from {result.uncompressed_bytes:,} B; "
            f"pruned={result.pruned_count}, total={result.total_backups})"
        )
    finally:
        db.close()


@app.command()
def restore(
    backup_path: Annotated[
        Path,
        typer.Argument(help="Path to a .db.zst catalog snapshot or .tar.zst full backup archive."),
    ],
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Restore even if the background worker lock is currently held.",
        ),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Safely restore catalog.db (and full archive data) with worker lock and integrity checks."""
    config = load_bootstrap_config()
    config.ensure_directories()
    try:
        result = restore_backup_archive(backup_path, config, force=force)
    except (RestoreLockError, FileNotFoundError, ValueError, OSError) as exc:
        typer.secho(f"Restore failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(json.dumps(result, indent=2))
        return

    typer.echo(
        f"Restored {result['archive_type']} backup into {result['catalog_db_path']} "
        f"(from {result['backup_path']})"
    )


@app.command()
def verify(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Verify catalog SQLite integrity, schema version, orphan proxies, and variants."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        health = verify_catalog_health(db, config)
        if as_json:
            typer.echo(health.model_dump_json(indent=2))
        else:
            status_word = "OK" if health.ok else "FAILED"
            typer.echo(
                f"Catalog Verification: {status_word} "
                f"(integrity={health.integrity_status}, schema=v{health.schema_version})"
            )
            typer.echo(
                f"  Assets={health.asset_count}  Proxies={health.proxy_count} "
                f"(orphans={health.orphan_proxy_count})  MissingVariants={health.missing_variant_count}  "
                f"DeadLetters={health.dead_letter_count}"
            )
            for warn in health.warnings:
                typer.echo(f"  WARNING: {warn}")
        if not health.ok:
            raise typer.Exit(code=1)
    finally:
        db.close()


@app.command(name="export-book")
def export_book(
    book_id: Annotated[int, typer.Argument(help="Photo book ID to render and export.")],
    fmt: Annotated[
        str,
        typer.Option("--format", help="Output format: pdf (default) or spread_jpegs."),
    ] = "pdf",
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Optional destination path for the rendered book export."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Render a print-ready PDF or 300-DPI spread JPEG package for a photo book."""
    cleaned_fmt = fmt.strip().lower()
    if cleaned_fmt not in ("pdf", "spread_jpegs"):
        typer.secho(
            "Invalid --format. Choose pdf or spread_jpegs.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    try:
        from mirrormere.worker.handlers.book_exporter import export_photo_book
    except ImportError as exc:
        typer.secho(f"Photo book exporter unavailable: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        req = BookExportRequest(
            format=cleaned_fmt,  # type: ignore[arg-type]
            output_path=str(output.expanduser().resolve()) if output is not None else None,
        )
        try:
            result = export_photo_book(db, config, book_id, req)
        except (KeyError, ValueError) as exc:
            typer.secho(f"Export failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return

        typer.echo(
            f"Exported photo book #{result.book_id} ({result.format}): {result.output_path} "
            f"(pages={result.page_count}, bytes={result.byte_size:,}, "
            f"dpi_warnings={result.dpi_warning_count})"
        )
    finally:
        db.close()


@app.command()
def token(
    rotate: Annotated[
        bool,
        typer.Option("--rotate", help="Generate and store a fresh Tailscale companion bearer token."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Display or rotate the Tailscale mobile companion bearer token."""
    config = load_bootstrap_config()
    config.ensure_directories()
    token_val = ensure_or_rotate_bearer_token(
        rotate=rotate,
        data_dir=config.data_dir,
        use_keyring=_should_use_keyring(),
    )
    payload = {
        "token": token_val,
        "rotated": rotate,
        "hint": mask_secret_hint(token_val),
        "header": f"Authorization: Bearer {token_val}",
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
        return

    action = "Rotated" if rotate else "Active"
    typer.echo(f"{action} Tailscale companion bearer token:")
    typer.echo(f"  Token:  {token_val}")
    typer.echo(f"  Header: Authorization: Bearer {token_val}")


@app.command(name="export-gallery")
def export_gallery(
    collection_id: Annotated[
        int,
        typer.Argument(help="Collection ID to export as a self-contained static web gallery."),
    ],
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Destination directory for the exported static gallery."),
    ] = None,
    password: Annotated[
        str | None,
        typer.Option(
            "--password",
            help="Optional password to encrypt the gallery with PBKDF2-SHA256 + AES-256-GCM.",
        ),
    ] = None,
    max_edge: Annotated[
        int,
        typer.Option("--max-edge", help="Maximum long edge in pixels for display WebP images."),
    ] = 1920,
    title: Annotated[
        str | None,
        typer.Option("--title", help="Optional gallery title override."),
    ] = None,
    subtitle: Annotated[
        str | None,
        typer.Option("--subtitle", help="Optional gallery subtitle."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Export a collection as a self-contained static web gallery (optionally encrypted)."""
    try:
        from mirrormere.worker.handlers.gallery_exporter import export_static_web_gallery
    except ImportError as exc:
        typer.secho(f"Static gallery exporter unavailable: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        req = StaticGalleryExportRequest(
            title=title,
            subtitle=subtitle,
            output_dir=str(output.expanduser().resolve()) if output is not None else None,
            password=password,
            max_long_edge=max_edge,
        )
        try:
            result = export_static_web_gallery(db, config, collection_id, req)
        except (KeyError, ValueError) as exc:
            typer.secho(f"Export failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        if as_json:
            typer.echo(result.model_dump_json(indent=2))
            return

        enc_label = "encrypted (AES-256-GCM)" if result.encrypted else "unencrypted"
        typer.echo(
            f"Exported static web gallery for collection #{result.collection_id} ({enc_label}): "
            f"{result.index_html_path} (assets={result.asset_count}, bytes={result.total_bytes:,})"
        )
    finally:
        db.close()


@app.command()
def pause(
    lane: str | None = typer.Argument(None, help="Optional pipeline lane name; omit to pause all."),
) -> None:
    """Pause one pipeline lane or all background lanes."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.write_tx() as conn:
            if lane is not None:
                ok = jobs_q.pause_lane(conn, lane)
                if not ok:
                    typer.secho(f"Unknown pipeline lane: {lane}", fg=typer.colors.RED, err=True)
                    raise typer.Exit(code=1)
                typer.echo(f"Paused lane: {lane}")
            else:
                count = jobs_q.pause_all_lanes(conn)
                typer.echo(f"Paused {count} background pipeline lanes.")
    finally:
        db.close()


@app.command()
def resume(
    lane: str | None = typer.Argument(None, help="Optional pipeline lane name; omit to resume all."),
) -> None:
    """Resume one pipeline lane or all lanes (honoring offline mode for cloud_optin)."""
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.write_tx() as conn:
            if lane is not None:
                ok = jobs_q.resume_lane(conn, lane)
                if not ok:
                    typer.secho(f"Unknown pipeline lane: {lane}", fg=typer.colors.RED, err=True)
                    raise typer.Exit(code=1)
                typer.echo(f"Resumed lane: {lane}")
            else:
                count = jobs_q.resume_all_lanes(conn)
                typer.echo(f"Resumed {count} pipeline lanes.")
    finally:
        db.close()


@app.command()
def offline(
    mode: str = typer.Argument(..., help="'on' to block all cloud AI calls, or 'off' to allow opt-in cloud."),
) -> None:
    """Toggle global offline_mode on or off."""
    normalized = mode.strip().lower()
    if normalized not in ("on", "off"):
        typer.secho("Mode must be 'on' or 'off'.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    enabled = normalized == "on"
    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.write_tx() as conn:
            new_version, _ = settings_q.patch_settings(
                conn,
                {"offline_mode": "true" if enabled else "false"},
            )
        typer.echo(f"Offline mode is now {'ON' if enabled else 'OFF'} (settings v{new_version})")
    finally:
        db.close()


@app.command(name="build-geonames")
def build_geonames(
    from_local_dir: Annotated[
        Path | None,
        typer.Option(
            "--from-local-dir",
            help="Build offline from a local directory containing GeoNames dumps/fixtures.",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help="Destination SQLite path (defaults to DATA_DIR/reference/geonames.db).",
        ),
    ] = None,
    no_landmarks: Annotated[
        bool,
        typer.Option(
            "--no-landmarks",
            help="Disable default --enrich-landmarks pack (parks, monuments, peaks, neighborhoods).",
        ),
    ] = False,
    landmark_countries: Annotated[
        str | None,
        typer.Option(
            "--landmark-countries",
            help="Comma-separated ISO-2 country codes for landmark enrichment.",
        ),
    ] = None,
) -> None:
    """Build offline GeoNames R-tree database (with --enrich-landmarks enabled by default)."""
    config = load_bootstrap_config()
    config.ensure_directories()
    target_output = output if output is not None else config.geonames_db_path

    module = _load_build_geonames_module()
    countries = (
        tuple(c.strip().upper() for c in landmark_countries.split(",") if c.strip())
        if landmark_countries
        else module.DEFAULT_LANDMARK_COUNTRIES
    )
    summary = module.build_geonames_db(
        output_path=target_output,
        from_local_dir=from_local_dir,
        enrich_landmarks=not no_landmarks,
        landmark_countries=countries,
    )
    typer.echo(
        f"Built {summary['output']} "
        f"(places={summary['place_count']}, countries={summary['countries']}, "
        f"has_landmarks={summary['has_landmarks']})"
    )


@app.command(name="install-desktop")
def install_desktop(
    xdg_data_home: Annotated[
        Path | None,
        typer.Option(
            "--xdg-data-home",
            help="Override XDG_DATA_HOME (defaults to $XDG_DATA_HOME or ~/.local/share).",
        ),
    ] = None,
) -> None:
    """Install Mirrormere .desktop launcher and SVG icon into user XDG directories."""
    desktop_template = get_desktop_template_path()
    icon_src = get_logo_svg_path()

    if (
        desktop_template is None
        or not desktop_template.is_file()
        or icon_src is None
        or not icon_src.is_file()
    ):
        typer.secho(
            "Missing desktop launcher assets (mirrormere.desktop.in / mirrormere.svg).",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    base_data = (
        xdg_data_home.expanduser()
        if xdg_data_home is not None
        else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")).expanduser()
    )
    apps_dir = base_data / "applications"
    icons_dir = base_data / "icons" / "hicolor" / "scalable" / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    icons_dir.mkdir(parents=True, exist_ok=True)

    icon_dest = icons_dir / "mirrormere.svg"
    shutil.copy2(icon_src, icon_dest)
    os.chmod(icon_dest, 0o644)

    exec_cmd = " ".join(_resolve_cli_command()) + " open"
    rendered = (
        desktop_template.read_text(encoding="utf-8")
        .replace("@EXEC@", exec_cmd)
        .replace("@ICON@", str(icon_dest))
    )
    desktop_dest = apps_dir / "mirrormere.desktop"
    desktop_dest.write_text(rendered, encoding="utf-8")
    os.chmod(desktop_dest, 0o644)

    updater = shutil.which("update-desktop-database")
    if updater:
        subprocess.run(
            [updater, str(apps_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    typer.echo(f"Installed desktop entry: {desktop_dest}")
    typer.echo(f"Installed SVG icon:      {icon_dest}")
    typer.echo(f"Exec command:            {exec_cmd}")


# ============================================================================
# Phase 1 Studio CLI Commands: models, import-card, denoise & mcp
# ============================================================================


@models_app.command(name="list")
def models_list(
    category: Annotated[
        str | None,
        typer.Option("--category", help="Optional category filter: denoise, masks, pets, vision."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """List optional local AI models, SHA-256 verification metadata, and install status."""
    from mirrormere import models_manager as mm

    config = load_bootstrap_config()
    try:
        items = mm.list_models(config.data_dir, category=category)
    except ValueError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    if as_json:
        typer.echo(json.dumps({"models": items}, indent=2))
        return

    typer.echo(f"Local AI Models ({len(items)}):")
    for m in items:
        state = "INSTALLED" if m["installed"] else "available"
        mb = m["size_bytes"] / (1024 * 1024) if m["size_bytes"] else 0.0
        typer.echo(
            f"  - {m['id']:<26} [{m['category']:<7}] {state:<9} "
            f"{mb:5.1f} MB  ({m['license_name']})  {m['name']}"
        )


@models_app.command(name="install")
def models_install(
    model_id: Annotated[str, typer.Argument(help="Catalog model ID to download and verify.")],
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Force offline check (blocks network downloads)."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Download, SHA-256 verify, and atomically install an optional local AI model."""
    from mirrormere import models_manager as mm

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        with db.read_conn() as conn:
            db_offline = settings_q.is_offline_mode(conn)
    finally:
        db.close()

    try:
        installed = mm.install_model(
            config.data_dir,
            model_id,
            offline_mode=(offline or db_offline),
        )
    except (mm.OfflineModeError, mm.ModelNotFoundError, mm.ChecksumMismatchError, ValueError) as exc:
        typer.secho(f"Model install failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        typer.secho(f"Model download error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(json.dumps(installed, indent=2))
        return

    typer.echo(
        f"Installed {installed['id']} -> {installed['installed_path']} "
        f"(sha256={installed['installed_sha256']})"
    )


@models_app.command(name="verify")
def models_verify(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Verify SHA-256 integrity of every installed local AI model on disk."""
    from mirrormere import models_manager as mm

    config = load_bootstrap_config()
    report = mm.verify_models(config.data_dir)
    if as_json:
        typer.echo(json.dumps(report, indent=2))
    else:
        status_word = "OK" if report["ok"] else "FAILED"
        typer.echo(
            f"Model Verification: {status_word} "
            f"(checked={report['checked_count']}, valid={report['valid_count']}, "
            f"corrupt={report['corrupt_count']})"
        )
        for item in report["results"]:
            typer.echo(f"  - {item['id']:<26} {item['status']:<18} {item['path']}")

    if not report["ok"]:
        raise typer.Exit(code=1)


@models_app.command(name="remove")
def models_remove(
    model_id: Annotated[str, typer.Argument(help="Model ID to remove from DATA_DIR/models/.")],
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Remove an installed local AI model and its sidecar manifests."""
    from mirrormere import models_manager as mm

    config = load_bootstrap_config()
    try:
        res = mm.remove_model(config.data_dir, model_id)
    except mm.ModelNotFoundError as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if as_json:
        typer.echo(json.dumps(res, indent=2))
        return

    if res["removed"]:
        typer.echo(f"Removed model {res['id']} (freed {res['freed_bytes']:,} bytes).")
    else:
        typer.echo(f"Model {res['id']} was not installed.")


@app.command(name="import-card")
def import_card(
    source_dir: Annotated[
        Path,
        typer.Argument(help="Mounted SD card or camera shoot directory to import from."),
    ],
    library_id: Annotated[
        int,
        typer.Option("--library-id", help="Destination Mirrormere library ID."),
    ],
    template: Annotated[
        str,
        typer.Option(
            "--template",
            help="Destination folder template ({YYYY}, {MM}, {DD}, {Month}, {Shoot}).",
        ),
    ] = "{YYYY}/{MM}/{YYYY}-{MM}-{DD}",
    shoot: Annotated[
        str,
        typer.Option("--shoot", help="Optional shoot label for {Shoot} expansion."),
    ] = "",
    preset: Annotated[
        str | None,
        typer.Option("--preset", help="Optional edit preset ID or slug to apply on import."),
    ] = None,
    house_style: Annotated[
        bool,
        typer.Option("--house-style", help="Apply the configured House Style preset on import."),
    ] = False,
    auto_horizon: Annotated[
        bool,
        typer.Option("--auto-horizon", help="Run automatic horizon leveling on imported photos."),
    ] = False,
    ai_denoise: Annotated[
        bool,
        typer.Option("--ai-denoise", help="Enqueue RAW AI Denoise on high-ISO imported RAWs."),
    ] = False,
    min_denoise_iso: Annotated[
        int,
        typer.Option("--min-denoise-iso", help="Minimum ISO threshold for --ai-denoise."),
    ] = 1600,
    normalize_filenames: Annotated[
        bool,
        typer.Option("--normalize-filenames", help="Rename copied files to YYYYMMDD-HHMMSS_Camera.ext."),
    ] = False,
    include_duplicates: Annotated[
        bool,
        typer.Option("--include-duplicates", help="Import files even if already present in catalog."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Scan and report duplicates without copying files."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Import photos & videos from an SD card / camera folder with pre-copy deduplication."""
    from mirrormere.worker.handlers.sd_importer import (
        SdImportRequest,
        execute_card_import,
        scan_import_source,
    )

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        if dry_run:
            try:
                scan = scan_import_source(db, source_dir)
            except (FileNotFoundError, PermissionError, ValueError) as exc:
                typer.secho(f"Scan failed: {exc}", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=1) from exc
            if as_json:
                typer.echo(json.dumps(scan, indent=2))
                return
            typer.echo(
                f"Dry-run scan of {scan['source_dir']}: "
                f"total={scan['total_files']}, new={scan['new_files']}, "
                f"duplicates={scan['duplicate_files']}, raw+jpeg_pairs={scan['raw_jpeg_pair_count']}, "
                f"new_bytes={scan['new_bytes']:,}"
            )
            return

        preset_id: int | None = None
        preset_slug: str | None = None
        if preset is not None and preset.strip():
            if preset.strip().isdigit():
                preset_id = int(preset.strip())
            else:
                preset_slug = preset.strip()

        req = SdImportRequest(
            source_dir=str(source_dir),
            target_library_id=library_id,
            skip_duplicates=not include_duplicates,
            folder_template=template,
            shoot_name=shoot,
            normalize_filenames=normalize_filenames,
            preset_id=preset_id,
            preset_slug=preset_slug,
            apply_house_style=house_style,
            auto_horizon=auto_horizon,
            enqueue_ai_denoise=ai_denoise,
            min_denoise_iso=min_denoise_iso,
        )
        try:
            result = execute_card_import(db, config, req)
        except (FileNotFoundError, PermissionError, ValueError) as exc:
            typer.secho(f"Import failed: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc

        if as_json:
            typer.echo(json.dumps(result, indent=2))
            return

        typer.echo(
            f"Import {result['import_id']} complete: "
            f"imported={result['imported_count']}, skipped_duplicates={result['skipped_duplicate_count']}, "
            f"failed={result['failed_count']}, bytes={result['bytes_copied']:,}"
        )
    finally:
        db.close()


@app.command()
def denoise(
    asset_id_or_path: Annotated[
        str,
        typer.Argument(help="Catalog asset ID (integer) or path to an image/RAW file."),
    ],
    model: Annotated[
        str,
        typer.Option("--model", help="Denoise model ID ('auto', 'rawnind-utnet2-bayer', etc.)."),
    ] = "auto",
    strength: Annotated[
        float,
        typer.Option("--strength", min=0.0, max=100.0, help="Denoise strength 0-100."),
    ] = 70.0,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Optional output path when denoising a standalone file."),
    ] = None,
    queue: Annotated[
        bool,
        typer.Option("--queue", help="Enqueue a background raw_ai_denoise job (catalog asset IDs)."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output."),
    ] = False,
) -> None:
    """Run or enqueue local RAW AI Denoise for a catalog asset ID or standalone image path."""
    cleaned = asset_id_or_path.strip()
    config = load_bootstrap_config()

    if cleaned.isdigit():
        asset_id = int(cleaned)
        db = _open_migrated_db(config)
        try:
            with db.read_conn() as conn:
                row = conn.execute(
                    "SELECT id, filename, is_raw FROM assets WHERE id = ? AND status = 'active'",
                    (asset_id,),
                ).fetchone()
            if row is None:
                typer.secho(f"Asset {asset_id} not found.", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=1)

            if not queue:
                try:
                    from mirrormere.imaging import raw_denoise as rd  # type: ignore[import-not-found]

                    runner = (
                        getattr(rd, "run_raw_ai_denoise", None)
                        or getattr(rd, "process_raw_ai_denoise", None)
                        or getattr(rd, "denoise_asset", None)
                    )
                    if callable(runner):
                        resolved_model = None if model == "auto" else model
                        res = runner(
                            db,
                            config,
                            asset_id,
                            model_id=resolved_model,
                            amount=float(strength),
                        )
                        payload = res if isinstance(res, dict) else {"asset_id": asset_id, "result": str(res)}
                        if as_json:
                            typer.echo(json.dumps(payload, indent=2, default=str))
                        else:
                            typer.echo(f"Denoised asset #{asset_id} with model={model}")
                        return
                except ImportError:
                    pass

            with db.write_tx() as conn:
                jid, created = jobs_q.enqueue_job(
                    conn,
                    lane="thumbs",
                    job_type="raw_ai_denoise",
                    dedupe_key=f"raw_ai_denoise:{asset_id}",
                    priority=40,
                    asset_id=asset_id,
                    payload={
                        "asset_id": asset_id,
                        "model_id": None if model == "auto" else model,
                        "device": "auto",
                        "amount": float(strength),
                        "source": "cli",
                    },
                )
            payload = {
                "asset_id": asset_id,
                "job_id": int(jid),
                "created": bool(created),
                "model_id": model,
                "strength": float(strength),
                "status": "queued",
            }
            if as_json:
                typer.echo(json.dumps(payload, indent=2))
            else:
                typer.echo(
                    f"Queued raw_ai_denoise job #{jid} for asset #{asset_id} "
                    f"(model={model}, strength={strength:.0f})"
                )
            return
        finally:
            db.close()

    # Standalone file mode (strictly read-only on source, writes new output file)
    src_path = Path(cleaned).expanduser().resolve()
    if not src_path.is_file():
        typer.secho(f"File not found: {cleaned}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    dest_path = (
        output.expanduser().resolve()
        if output is not None
        else src_path.with_name(f"{src_path.stem}_denoised.png")
    )
    if dest_path == src_path:
        typer.secho("Refusing to overwrite original file in place.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)

    import cv2
    import numpy as np
    from PIL import Image

    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(src_path, open_flags)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    finally:
        os.close(fd)

    h_strength = max(1.0, min(15.0, float(strength) * 0.12))
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    denoised_bgr = cv2.fastNlMeansDenoisingColored(
        bgr,
        None,
        h=h_strength,
        hColor=h_strength,
        templateWindowSize=7,
        searchWindowSize=21,
    )
    denoised_rgb = cv2.cvtColor(denoised_bgr, cv2.COLOR_BGR2RGB)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = dest_path.parent / f".tmp.{dest_path.name}.{os.getpid()}"
    try:
        Image.fromarray(denoised_rgb, mode="RGB").save(tmp_out, format="PNG")
        os.replace(tmp_out, dest_path)
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_out.exists():
                tmp_out.unlink()
        raise

    out_payload = {
        "source_path": str(src_path),
        "output_path": str(dest_path),
        "model_id": model,
        "strength": float(strength),
        "engine": "opencv_nlm_cpu",
        "width": int(denoised_rgb.shape[1]),
        "height": int(denoised_rgb.shape[0]),
    }
    if as_json:
        typer.echo(json.dumps(out_payload, indent=2))
    else:
        typer.echo(f"Denoised {src_path.name} -> {dest_path} (engine=opencv_nlm_cpu)")


@app.command()
def mcp(
    allow_edits: Annotated[
        bool,
        typer.Option(
            "--allow-edits",
            help="Opt in to non-destructive catalog edits/collections/denoise jobs (default read-only).",
        ),
    ] = False,
) -> None:
    """Run the local stdio JSON-RPC 2.0 Model Context Protocol (MCP) server (zero TCP ports)."""
    from mirrormere.mcp_server import MirrormereMCPServer

    config = load_bootstrap_config()
    db = _open_migrated_db(config)
    try:
        server = MirrormereMCPServer(db, config, allow_edits=allow_edits)
        server.serve_stdio()
    finally:
        db.close()


@app.command(name="gpu-worker")
def gpu_worker(
    server: Annotated[
        str,
        typer.Option(
            "--server",
            help="Primary Mirrormere server URL (e.g. https://homelab.tail262ce0.ts.net).",
        ),
    ],
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Admin device bearer token (or set MIRRORMERE_GPU_TOKEN / --token-file).",
        ),
    ] = None,
    token_file: Annotated[
        Path | None,
        typer.Option(
            "--token-file",
            help="Path to file containing the admin device bearer token.",
        ),
    ] = None,
    worker_id: Annotated[
        str | None,
        typer.Option(
            "--worker-id",
            help="Optional custom worker ID reported in status & logs.",
        ),
    ] = None,
    poll_interval: Annotated[
        float,
        typer.Option(
            "--poll-interval",
            help="Idle poll interval in seconds.",
        ),
    ] = 2.0,
    concurrency: Annotated[
        int | None,
        typer.Option(
            "--concurrency",
            min=1,
            max=8,
            help="Number of pipelined worker slots overlapping network/CPU I/O around CUDA (default: auto).",
        ),
    ] = None,
    once: Annotated[
        bool,
        typer.Option(
            "--once",
            help="Send heartbeat, process at most one pending job, and exit.",
        ),
    ] = False,
) -> None:
    """Run a remote CUDA/GPU compute worker accelerating a Homelab Mirrormere instance."""
    import logging

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from mirrormere.worker.gpu_client import run_gpu_worker_cli

    run_gpu_worker_cli(
        server_url=server,
        token=token,
        token_file=token_file,
        worker_id=worker_id,
        poll_interval_s=poll_interval,
        concurrency=concurrency,
        once=once,
    )


if __name__ == "__main__":
    app()
