"""Tests for wheel-safe package resource resolution (importlib.resources) and Hatchling wheel bundling."""

from __future__ import annotations

import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mirrormere import config, resources
from mirrormere.api.app import create_app
from mirrormere.api.routes import public_site
from mirrormere.cli import _load_build_geonames_module
from mirrormere.db.connection import Database

EXPECTED_SHARE_ASSETS = (
    "share-gallery.js",
    "share-gallery.css",
    "public-home.js",
    "public-home.css",
    "offline-gallery.js",
    "offline-gallery.css",
)


def test_get_migrations_dir_resolves_all_numbered_migrations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIRRORMERE_MIGRATIONS_DIR", raising=False)
    mig_dir = resources.get_migrations_dir()
    assert mig_dir.is_dir()
    assert config.get_migrations_dir() == mig_dir

    sql_files = sorted(p.name for p in mig_dir.glob("*.sql"))
    prefixes = {name.split("_", 1)[0] for name in sql_files}
    for num in range(1, 18):
        expected_prefix = f"{num:04d}"
        assert expected_prefix in prefixes, (
            f"Missing SQL migration {expected_prefix} in {mig_dir}: found {sql_files}"
        )


def test_get_migrations_dir_respects_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom_migrations"
    custom.mkdir()
    monkeypatch.setenv("MIRRORMERE_MIGRATIONS_DIR", str(custom))
    assert resources.get_migrations_dir() == custom.resolve()
    assert config.get_migrations_dir() == custom.resolve()


def test_get_share_static_dir_resolves_all_vite_bundles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIRRORMERE_SHARE_STATIC_DIR", raising=False)
    share_dir = resources.get_share_static_dir()
    assert share_dir.is_dir()
    for filename in EXPECTED_SHARE_ASSETS:
        asset = share_dir / filename
        assert asset.is_file(), f"Missing built static share bundle: {asset}"
        assert asset.stat().st_size > 0


def test_get_logo_desktop_screenshot_and_geonames_helpers() -> None:
    logo = resources.get_logo_svg_path()
    assert logo is not None and logo.is_file()
    assert "<svg" in logo.read_text(encoding="utf-8")

    desktop = resources.get_desktop_template_path()
    assert desktop is not None and desktop.is_file()
    assert "[Desktop Entry]" in desktop.read_text(encoding="utf-8")

    builder = resources.get_geonames_builder_path()
    assert builder is not None and builder.is_file()
    assert builder.name == "build-geonames.py"
    mod = _load_build_geonames_module()
    assert callable(getattr(mod, "build_geonames_db", None))

    # Screenshot lookup rejects traversal and resolves valid repo screenshot if present
    assert resources.get_site_screenshot_path("../pyproject.toml") is None
    assert resources.get_site_screenshot_path("sub/01-timeline-grid.png") is None
    shot = resources.get_site_screenshot_path("01-timeline-grid.png")
    assert shot is not None and shot.is_file()


def test_get_frontend_dist_dir_explicit_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_dir = tmp_path / "empty_dist"
    empty_dir.mkdir()
    valid_dir = tmp_path / "valid_dist"
    valid_dir.mkdir()
    (valid_dir / "index.html").write_text("<!doctype html><div id='root'></div>", encoding="utf-8")

    assert resources.get_frontend_dist_dir(explicit=valid_dir) == valid_dir.resolve()

    monkeypatch.setenv("MIRRORMERE_FRONTEND_DIST_DIR", str(valid_dir))
    assert resources.get_frontend_dist_dir() == valid_dir.resolve()

    monkeypatch.setenv("MIRRORMERE_FRONTEND_DIST_DIR", str(empty_dir))
    assert resources.get_frontend_dist_dir(explicit=empty_dir) != empty_dir.resolve()


def test_resources_prefer_installed_wheel_package_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate an installed wheel (no repo checkout) and verify importlib.resources takes precedence."""
    fake_pkg = tmp_path / "site-packages" / "mirrormere"
    fake_migs = fake_pkg / "data" / "migrations"
    fake_share = fake_pkg / "static" / "share"
    fake_migs.mkdir(parents=True)
    fake_share.mkdir(parents=True)

    (fake_migs / "0001_initial_schema.sql").write_text("-- wheel migration\n", encoding="utf-8")
    (fake_share / "public-home.js").write_text("console.log('wheel');\n", encoding="utf-8")
    (fake_pkg / "data" / "mirrormere.svg").write_text("<svg id='wheel-logo'/>", encoding="utf-8")
    (fake_pkg / "data" / "mirrormere.desktop.in").write_text("[Desktop Entry]\n", encoding="utf-8")
    (fake_pkg / "static" / "index.html").write_text("<div id='root'></div>", encoding="utf-8")

    monkeypatch.delenv("MIRRORMERE_MIGRATIONS_DIR", raising=False)
    monkeypatch.delenv("MIRRORMERE_SHARE_STATIC_DIR", raising=False)
    monkeypatch.delenv("MIRRORMERE_FRONTEND_DIST_DIR", raising=False)
    monkeypatch.setattr(resources.importlib.resources, "files", lambda pkg: fake_pkg)
    monkeypatch.setattr(resources, "get_repo_root", lambda: tmp_path / "nonexistent-checkout")

    assert resources.get_migrations_dir() == fake_migs.resolve()
    assert resources.get_share_static_dir() == fake_share.resolve()
    assert resources.get_logo_svg_path() == (fake_pkg / "data" / "mirrormere.svg").resolve()
    assert resources.get_desktop_template_path() == (fake_pkg / "data" / "mirrormere.desktop.in").resolve()
    assert resources.get_frontend_dist_dir() == (fake_pkg / "static").resolve()


def test_public_site_logo_uses_resources(tmp_path: Path) -> None:
    assert public_site._find_logo_path() == resources.get_logo_svg_path()

    cfg = config.BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
    )
    try:
        with TestClient(app) as client:
            resp = client.get("/site/logo.svg")
            assert resp.status_code == 200
            assert "image/svg+xml" in resp.headers["content-type"]
            assert "<svg" in resp.text
    finally:
        db.close()


def test_pyproject_hatch_wheel_packaging_metadata() -> None:
    pyproject_path = resources.get_repo_root() / "pyproject.toml"
    parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    wheel_cfg = parsed["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "backend/mirrormere" in wheel_cfg["packages"]

    artifacts = wheel_cfg.get("artifacts", [])
    force_include = wheel_cfg.get("force-include", {})

    assert force_include.get("db/migrations") == "mirrormere/data/migrations"
    assert force_include.get("share/mirrormere.svg") == "mirrormere/data/mirrormere.svg"
    assert (
        "backend/mirrormere/static/share/*" in artifacts
        or force_include.get("backend/mirrormere/static/share") == "mirrormere/static/share"
    )


def test_hatchling_wheel_build_contains_bundled_resources(tmp_path: Path) -> None:
    """Build an actual wheel when uv + cached hatchling are available and inspect its archive."""
    uv_bin = shutil.which("uv")
    if not uv_bin:
        pytest.skip("uv CLI not installed in test environment")

    repo_root = resources.get_repo_root()
    out_dir = tmp_path / "wheelhouse"
    out_dir.mkdir()

    proc = subprocess.run(
        [uv_bin, "build", "--wheel", "--offline", "-o", str(out_dir), str(repo_root)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"Offline hatchling wheel build unavailable in this environment: {proc.stderr.strip()}")

    wheels = list(out_dir.glob("mirrormere-*.whl"))
    assert len(wheels) == 1, f"Expected 1 built wheel in {out_dir}, got {wheels}"

    with zipfile.ZipFile(wheels[0], "r") as zf:
        names = set(zf.namelist())
        assert "mirrormere/resources.py" in names
        assert "mirrormere/data/mirrormere.svg" in names
        assert "mirrormere/data/mirrormere.desktop.in" in names

        for num in range(1, 18):
            prefix = f"mirrormere/data/migrations/{num:04d}_"
            assert any(n.startswith(prefix) and n.endswith(".sql") for n in names), (
                f"Wheel missing migration {prefix}*.sql"
            )

        for asset in EXPECTED_SHARE_ASSETS:
            assert f"mirrormere/static/share/{asset}" in names, (
                f"Wheel missing static share bundle: {asset}"
            )
