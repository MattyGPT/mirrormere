"""FastAPI application factory for Mirrormere M1."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from mirrormere import APP_NAME, __version__
from mirrormere import auth as auth_core
from mirrormere.api.events import EventHub
from mirrormere.api.events import router as events_router
from mirrormere.api.routes import (
    assets,
    books,
    bursts_duplicates,
    cloud,
    collections_memories,
    creative_ask,
    edits_xmp,
    folders,
    frontier,
    fs,
    geo,
    inbox,
    libraries,
    map_ocr,
    media,
    mobile,
    ops,
    people_faces,
    pipeline,
    public_site,
    search,
    settings,
    sharing,
)
from mirrormere.api.routes import auth as auth_routes
from mirrormere.api.security import (
    TEST_HOSTNAMES,
    LocalhostSecurityMiddleware,
    _parse_host_header,
    generate_csrf_token,
    is_loopback_host,
)
from mirrormere.api.theme import OmarchyThemeWatcher, load_theme
from mirrormere.config import BootstrapConfig, get_repo_root, load_bootstrap_config
from mirrormere.db.connection import Database
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import BootstrapResponse, ThemeResponse


def resolve_static_dir(explicit: Path | None = None) -> Path | None:
    """Locate the built frontend SPA directory (packaged static/ or frontend/dist/)."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit).expanduser().resolve())
    candidates.append(Path(__file__).resolve().parents[1] / "static")
    candidates.append(get_repo_root() / "frontend" / "dist")

    for candidate in candidates:
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    return None


def create_app(
    *,
    config: BootstrapConfig | None = None,
    db: Database | None = None,
    csrf_token: str | None = None,
    allowed_ports: Iterable[int] | None = None,
    extra_allowed_hosts: Iterable[str] = (),
    allow_test_hosts: bool = True,
    bearer_token: str | None = None,
    read_only_mode: bool | None = None,
    theme_dir: Path | None = None,
    enable_theme_watcher: bool = True,
    allow_hyprctl: bool = True,
    static_dir: Path | None = None,
    use_keyring: bool = True,
    probe_llama_in_status: bool = True,
    sse_keepalive_sec: float = 15.0,
    pipeline_sse_interval_sec: float = 2.0,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
    visual_image_embedder: Callable[[Any], Any] | None = None,
    ocr_engine: Any | None = None,
    video_transcriber: Any | None = None,
    mask_engine: Any | None = None,
    pet_engine: Any | None = None,
    cloud_transport: Any | None = None,
    native_folder_picker: Callable[..., Any] | None = None,
) -> FastAPI:
    """Create and configure the Mirrormere FastAPI application."""
    resolved_config = config if config is not None else load_bootstrap_config()
    owns_db = db is None
    database = db if db is not None else Database(resolved_config.catalog_db_path)
    session_csrf = csrf_token if csrf_token is not None else generate_csrf_token()
    event_hub = EventHub()

    resolved_read_only = (
        read_only_mode
        if read_only_mode is not None
        else os.environ.get("MIRRORMERE_READ_ONLY", "").strip().lower() in ("1", "true", "yes")
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not resolved_read_only:
            resolved_config.ensure_directories()
            database.migrate(backups_dir=resolved_config.backups_dir)
            from mirrormere import auth as auth_core

            with database.write_tx() as conn:
                auth_core.ensure_auth_tables(conn)
            if os.environ.get("MIRRORMERE_TOTP_KEY", "").strip():
                auth_core.migrate_plaintext_totp_secrets(database)
        event_hub.bind_loop(asyncio.get_running_loop())

        watcher: OmarchyThemeWatcher | None = None
        if enable_theme_watcher:
            watcher = OmarchyThemeWatcher(
                on_change=lambda theme: event_hub.publish("theme_updated", theme.model_dump()),
                theme_dir=theme_dir,
                allow_hyprctl=allow_hyprctl,
            )
            watcher.start()
        app.state.theme_watcher = watcher

        pipeline_watcher_task: asyncio.Task[None] | None = None
        if pipeline_sse_interval_sec > 0:
            pipeline_watcher_task = asyncio.create_task(
                pipeline.run_pipeline_progress_broadcaster(
                    app,
                    interval_sec=pipeline_sse_interval_sec,
                ),
                name="mirrormere-pipeline-sse-broadcaster",
            )
        app.state.pipeline_watcher_task = pipeline_watcher_task

        try:
            yield
        finally:
            if pipeline_watcher_task is not None:
                pipeline_watcher_task.cancel()
                with suppress(asyncio.CancelledError):
                    await pipeline_watcher_task
            if watcher is not None:
                watcher.stop()
            event_hub.close()
            if owns_db:
                database.close()

    app = FastAPI(
        title=APP_NAME,
        version=__version__,
        lifespan=lifespan,
    )

    app.state.config = resolved_config
    app.state.db = database
    app.state.csrf_token = session_csrf
    app.state.event_hub = event_hub
    app.state.theme_dir = theme_dir
    app.state.allow_hyprctl = allow_hyprctl
    app.state.use_keyring = use_keyring
    app.state.probe_llama_in_status = probe_llama_in_status
    app.state.sse_keepalive_sec = sse_keepalive_sec
    app.state.query_embedder = query_embedder
    app.state.visual_query_embedder = visual_query_embedder
    app.state.visual_image_embedder = visual_image_embedder
    app.state.ocr_engine = ocr_engine
    app.state.video_transcriber = video_transcriber
    app.state.mask_engine = mask_engine
    app.state.pet_engine = pet_engine
    app.state.cloud_transport = cloud_transport
    app.state.native_folder_picker = native_folder_picker
    app.state.llama_status_cache = {}
    app.state.pipeline_last_fingerprint = None
    app.state.hardware_profile = None
    app.state.read_only_mode = resolved_read_only

    @app.get("/api/healthz", tags=["health"])
    def healthz_endpoint() -> dict[str, Any]:
        return {
            "status": "ok",
            "app": APP_NAME,
            "version": __version__,
            "read_only": resolved_read_only,
        }

    @app.get("/api/bootstrap", response_model=BootstrapResponse, tags=["bootstrap"])
    def bootstrap_endpoint(request: Request) -> BootstrapResponse:
        """Return initial UI bootstrap state including CSRF token, theme, libraries, and offline flag."""
        db_inst: Database = request.app.state.db
        with db_inst.read_conn() as conn:
            settings_version = settings_q.get_settings_version(conn)
            offline_mode = settings_q.is_offline_mode(conn)
            libs = libs_q.list_libraries(conn)

        theme = load_theme(
            request.app.state.theme_dir,
            allow_hyprctl=request.app.state.allow_hyprctl,
        )
        raw_host = request.headers.get("host", "127.0.0.1").split(":", 1)[0].strip().lower()
        is_remote = request.headers.get("x-mirrormere-edge") == "1" or (
            not is_loopback_host(raw_host) and raw_host != "testserver"
        )
        return BootstrapResponse(
            app_name=APP_NAME,
            version=__version__,
            csrf_token=request.app.state.csrf_token,
            theme=theme,
            settings_version=settings_version,
            libraries=libs,
            offline_mode=offline_mode,
            is_remote=is_remote,
            read_only=resolved_read_only,
        )

    @app.get("/api/theme", response_model=ThemeResponse, tags=["theme"])
    def theme_endpoint(request: Request) -> ThemeResponse:
        """Return current Omarchy theme tokens (with Tokyo Night dark fallback)."""
        return load_theme(
            request.app.state.theme_dir,
            allow_hyprctl=request.app.state.allow_hyprctl,
        )

    app.include_router(events_router)
    app.include_router(auth_routes.router)
    app.include_router(mobile.router)
    app.include_router(assets.router)
    app.include_router(folders.router)
    app.include_router(search.router)
    app.include_router(map_ocr.router)
    app.include_router(geo.router)
    app.include_router(bursts_duplicates.router)
    app.include_router(collections_memories.router)
    app.include_router(people_faces.router)
    app.include_router(edits_xmp.router)
    app.include_router(cloud.router)
    app.include_router(creative_ask.router)
    app.include_router(frontier.router)
    app.include_router(books.router)
    app.include_router(ops.router)
    app.include_router(media.router)
    app.include_router(media.api_router)
    app.include_router(fs.router)
    app.include_router(inbox.router)
    app.include_router(libraries.router)
    app.include_router(pipeline.router)
    app.include_router(settings.router)
    app.include_router(sharing.router)
    app.include_router(sharing.public_router)
    app.include_router(public_site.router)

    # Mount static SPA bundle with index.html fallback (never shadowing /api/*, /media/*, /s/*, or /site/*)
    resolved_static = resolve_static_dir(static_dir)
    if resolved_static is not None:
        assets_dir = resolved_static / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa-assets")

        index_html = resolved_static / "index.html"
        static_root_resolved = resolved_static.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(request: Request, full_path: str) -> Response:
            normalized = full_path.lstrip("/")
            if (
                normalized == "api"
                or normalized.startswith("api/")
                or normalized == "media"
                or normalized.startswith("media/")
                or normalized == "s"
                or normalized.startswith("s/")
                or normalized == "site"
                or normalized.startswith("site/")
            ):
                raise HTTPException(status_code=404, detail="Not found")

            # On public remote hosts (e.g. https://mirrormere.app/), unauthenticated visitors at "/"
            # land on the public Mirrormere homepage (with a Sign In CTA to /app); authenticated
            # owners (valid mm_session cookie) and localhost users go straight into the SPA.
            if normalized == "":
                parsed = _parse_host_header(request.headers.get("host", ""))
                host_name = parsed[0] if parsed is not None else "127.0.0.1"
                is_remote_req = (
                    request.headers.get("x-mirrormere-edge", "").strip() == "1"
                    or (not is_loopback_host(host_name) and host_name not in TEST_HOSTNAMES)
                )
                if is_remote_req:
                    sess_cookie = request.cookies.get(auth_core.SESSION_COOKIE_NAME)
                    has_session = bool(
                        sess_cookie
                        and auth_core.verify_session_token(
                            database,
                            sess_cookie,
                            require_mfa_verified=True,
                        )
                    )
                    if not has_session:
                        return public_site.render_homepage_response(request)

            no_cache_headers = {
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            }
            if normalized:
                candidate = (static_root_resolved / normalized).resolve()
                if candidate.is_relative_to(static_root_resolved) and candidate.is_file():
                    if candidate.suffix == ".webmanifest":
                        return FileResponse(
                            candidate,
                            media_type="application/manifest+json",
                            headers=no_cache_headers,
                        )
                    if candidate.name == "sw.js":
                        return FileResponse(candidate, headers=no_cache_headers)
                    return FileResponse(candidate)

            return FileResponse(index_html, headers=no_cache_headers)

    # Merge env-configured public hosts (e.g. MIRRORMERE_PUBLIC_HOSTS="mirrormere.app,www.mirrormere.app")
    env_hosts = [
        h.strip()
        for h in os.environ.get("MIRRORMERE_PUBLIC_HOSTS", "").split(",")
        if h.strip()
    ]
    merged_extra_hosts = tuple(dict.fromkeys([*extra_allowed_hosts, *env_hosts]))

    # Wrap with strict security middleware (Host allowlist, Passkey/MFA/Bearer remote auth, CSRF, Read-Only guard)
    app.add_middleware(
        LocalhostSecurityMiddleware,
        csrf_token=session_csrf,
        allowed_ports=allowed_ports,
        extra_allowed_hosts=merged_extra_hosts,
        allow_test_hosts=allow_test_hosts,
        bearer_token=bearer_token,
        db=database,
        read_only_mode=resolved_read_only,
    )

    return app
