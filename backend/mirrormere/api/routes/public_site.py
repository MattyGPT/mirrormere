"""Public Mirrormere product homepage & showcase asset routes (/about, /home, /site/*)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from mirrormere.config import get_repo_root
from mirrormere.worker.handlers.public_home_html import render_public_home_html
from mirrormere.worker.handlers.share_edge import get_oci_edge_config

router = APIRouter(tags=["public-site"])

_ALLOWED_SCREENSHOTS = frozenset(
    {
        "01-timeline-grid.png",
        "02-loupe-editor.png",
        "03-world-map.png",
        "04-photobook-builder.png",
        "05-share-gallery.png",
        "06-share-sheet-lightbox.png",
        "07-hybrid-search.png",
        "08-mobile-companion.png",
    }
)

_FALLBACK_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" fill="none">
  <rect x="8" y="8" width="112" height="112" rx="24" fill="#1a1b26" stroke="#2f3549" stroke-width="4"/>
  <circle cx="64" cy="64" r="36" stroke="#7aa2f7" stroke-width="5"/>
  <circle cx="64" cy="64" r="22" stroke="#c0caf5" stroke-width="2.5" stroke-opacity="0.85"/>
  <path d="M36 74 C48 66, 80 66, 92 74" stroke="#7aa2f7" stroke-width="3" stroke-linecap="round"/>
  <path d="M44 83 C54 78, 74 78, 84 83" stroke="#565f89" stroke-width="2.5" stroke-linecap="round"/>
  <circle cx="53" cy="52" r="5" fill="#7aa2f7" fill-opacity="0.9"/>
  <circle cx="64" cy="64" r="6" fill="#1a1b26" stroke="#7aa2f7" stroke-width="2.5"/>
</svg>"""


def _resolve_origin(request: Request) -> str:
    db = getattr(request.app.state, "db", None)
    edge_cfg = get_oci_edge_config(db)
    if edge_cfg.public_origin:
        return edge_cfg.public_origin.rstrip("/")
    return str(request.base_url).rstrip("/")


def _find_screenshot_path(filename: str) -> Path | None:
    if filename not in _ALLOWED_SCREENSHOTS:
        return None
    candidates = [
        get_repo_root() / "docs" / "screenshots" / filename,
        Path("/app/docs/screenshots") / filename,
        Path(__file__).resolve().parents[2] / "static" / "site" / filename,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _find_logo_path() -> Path | None:
    candidates = [
        get_repo_root() / "share" / "mirrormere.svg",
        Path("/app/share/mirrormere.svg"),
        Path(__file__).resolve().parents[2] / "static" / "icon.svg",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def render_homepage_response(request: Request) -> HTMLResponse:
    """Build the public Mirrormere homepage HTMLResponse."""
    html_body = render_public_home_html(public_origin=_resolve_origin(request))
    return HTMLResponse(
        content=html_body,
        status_code=200,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/about", response_class=HTMLResponse, include_in_schema=False)
@router.get("/home", response_class=HTMLResponse, include_in_schema=False)
def public_homepage_route(request: Request) -> HTMLResponse:
    """Serve the public Mirrormere product homepage."""
    return render_homepage_response(request)


@router.get("/site/screenshots/{filename}", include_in_schema=False)
def public_site_screenshot(filename: str) -> FileResponse:
    """Serve official Mirrormere product screenshots for the public homepage."""
    path = _find_screenshot_path(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(
        path=path,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/site/logo.svg", include_in_schema=False)
def public_site_logo() -> Response:
    """Serve the official Mirrormere SVG mark."""
    path = _find_logo_path()
    if path is not None:
        return FileResponse(
            path=path,
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "public, max-age=86400",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return Response(
        content=_FALLBACK_LOGO_SVG,
        media_type="image/svg+xml",
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )
