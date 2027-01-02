"""Wheel-safe package resource resolution with graceful dev-checkout fallbacks.

All helpers check installed wheel resources via ``importlib.resources.files("mirrormere")``
first and fall back to a source-tree repository layout so editable installs, local dev
checkouts, Docker containers, and built wheels all resolve assets identically.
"""

from __future__ import annotations

import importlib.resources
import os
from pathlib import Path


def get_repo_root() -> Path:
    """Resolve repository root when running from a source checkout."""
    # backend/mirrormere/resources.py -> parents[2] is repo root
    return Path(__file__).resolve().parents[2]


def _package_path(*parts: str) -> Path | None:
    """Resolve a path inside the installed ``mirrormere`` package via importlib.resources."""
    try:
        node = importlib.resources.files("mirrormere")
        for part in parts:
            node = node.joinpath(part)
        if isinstance(node, os.PathLike):
            return Path(os.fspath(node))
    except (ModuleNotFoundError, TypeError, ValueError, OSError):
        return None
    return None


def get_migrations_dir() -> Path:
    """Locate the directory containing numbered SQL catalog migrations (0001..N).

    Resolution order:
    1. ``MIRRORMERE_MIGRATIONS_DIR`` environment override.
    2. Packaged ``mirrormere/data/migrations`` via ``importlib.resources`` (when populated).
    3. Dev-checkout fallback ``<repo>/db/migrations``.
    """
    env_dir = os.environ.get("MIRRORMERE_MIGRATIONS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    packaged = _package_path("data", "migrations")
    if packaged is not None and packaged.is_dir() and any(packaged.glob("*.sql")):
        return packaged.resolve()

    return (get_repo_root() / "db" / "migrations").resolve()


def get_share_static_dir() -> Path:
    """Locate Vite-built static bundles for public share, home, and offline galleries.

    Resolution order:
    1. ``MIRRORMERE_SHARE_STATIC_DIR`` environment override.
    2. Packaged ``mirrormere/static/share`` via ``importlib.resources``.
    3. Dev-checkout fallback ``<repo>/backend/mirrormere/static/share``.
    """
    env_dir = os.environ.get("MIRRORMERE_SHARE_STATIC_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    packaged = _package_path("static", "share")
    if packaged is not None and packaged.is_dir():
        return packaged.resolve()

    return (get_repo_root() / "backend" / "mirrormere" / "static" / "share").resolve()


def get_logo_svg_path() -> Path | None:
    """Locate the official Mirrormere SVG mark (wheel data, packaged static, or dev checkout)."""
    candidates: list[Path] = []
    for pkg_parts in (("data", "mirrormere.svg"), ("static", "icon.svg")):
        pkg_cand = _package_path(*pkg_parts)
        if pkg_cand is not None:
            candidates.append(pkg_cand)
    candidates.append(get_repo_root() / "share" / "mirrormere.svg")
    candidates.append(Path("/app/share/mirrormere.svg"))

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def get_desktop_template_path() -> Path | None:
    """Locate ``mirrormere.desktop.in`` for XDG desktop entry installation."""
    candidates: list[Path] = []
    pkg_cand = _package_path("data", "mirrormere.desktop.in")
    if pkg_cand is not None:
        candidates.append(pkg_cand)
    candidates.append(get_repo_root() / "share" / "mirrormere.desktop.in")
    candidates.append(Path("/app/share/mirrormere.desktop.in"))

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def get_site_screenshot_path(filename: str) -> Path | None:
    """Locate a public product-page screenshot asset by basename (no path traversal)."""
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
        return None

    candidates: list[Path] = []
    pkg_cand = _package_path("static", "site", filename)
    if pkg_cand is not None:
        candidates.append(pkg_cand)
    candidates.append(get_repo_root() / "docs" / "screenshots" / filename)
    candidates.append(Path("/app/docs/screenshots") / filename)

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def get_frontend_dist_dir(explicit: Path | None = None) -> Path | None:
    """Locate the built React SPA directory containing ``index.html``.

    Resolution order:
    1. ``explicit`` path argument if provided.
    2. ``MIRRORMERE_FRONTEND_DIST_DIR`` environment override.
    3. Packaged ``mirrormere/static`` or ``mirrormere/data/frontend_dist``.
    4. Dev-checkout fallback ``<repo>/frontend/dist``.
    """
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit).expanduser())
    env_dir = os.environ.get("MIRRORMERE_FRONTEND_DIST_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())

    for pkg_parts in (("static",), ("data", "frontend_dist")):
        pkg_cand = _package_path(*pkg_parts)
        if pkg_cand is not None:
            candidates.append(pkg_cand)

    candidates.append(get_repo_root() / "frontend" / "dist")

    for cand in candidates:
        if cand.is_dir() and (cand / "index.html").is_file():
            return cand.resolve()
    return None


def get_geonames_builder_path() -> Path | None:
    """Locate the offline GeoNames R-tree database builder script (``build-geonames.py``)."""
    candidates: list[Path] = []
    env_path = os.environ.get("MIRRORMERE_GEONAMES_BUILDER", "").strip()
    if env_path:
        candidates.append(Path(env_path).expanduser())

    pkg_cand = _package_path("data", "build-geonames.py")
    if pkg_cand is not None:
        candidates.append(pkg_cand)

    candidates.append(get_repo_root() / "scripts" / "build-geonames.py")
    candidates.append(Path("/app/scripts/build-geonames.py"))

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None
