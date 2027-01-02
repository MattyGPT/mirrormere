"""Tests for native OS folder picker and read-only in-app directory browser routes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.routes import fs as fs_routes
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database


def _make_test_app(
    tmp_path: Path,
    *,
    native_folder_picker: Any | None = None,
) -> tuple[Any, Database]:
    cfg = BootstrapConfig(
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
        theme_dir=tmp_path / "no-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        native_folder_picker=native_folder_picker,
    )
    return app, db


def test_suggest_library_name() -> None:
    assert fs_routes.suggest_library_name("/mnt/media/photos") == "Photos"
    assert fs_routes.suggest_library_name("/mnt/media/2025-trip") == "2025 Trip"
    assert fs_routes.suggest_library_name("/mnt/media/my_summer_archive") == "My Summer Archive"
    assert fs_routes.suggest_library_name("/mnt/media/DSLR_Exports") == "DSLR Exports"
    assert fs_routes.suggest_library_name("/") == "Photo Library"


def test_pick_directory_requires_csrf(tmp_path: Path) -> None:
    app, db = _make_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            resp = client.post("/api/fs/pick-directory", json={})
            assert resp.status_code == 403
            assert "CSRF" in resp.json()["detail"]

            resp_bad = client.post(
                "/api/fs/pick-directory",
                json={},
                headers={CSRF_HEADER: "wrong-token"},
            )
            assert resp_bad.status_code == 403
    finally:
        db.close()


def test_pick_directory_selected_cancelled_unavailable(tmp_path: Path) -> None:
    target_dir = tmp_path / "2025-trip"
    target_dir.mkdir()
    calls: list[tuple[str | None, str | None]] = []

    def fake_selected(
        *, title: str | None = None, initial_path: str | None = None
    ) -> dict[str, Any]:
        calls.append((title, initial_path))
        return {
            "status": "selected",
            "path": str(target_dir),
            "backend": "xdg-desktop-portal",
        }

    app, db = _make_test_app(tmp_path, native_folder_picker=fake_selected)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Selected (also verifies suggested_name auto-population and param forwarding)
            resp = client.post(
                "/api/fs/pick-directory",
                json={"title": "Pick Photos", "initial_path": str(tmp_path)},
                headers=headers,
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "selected"
            assert body["path"] == str(target_dir)
            assert body["suggested_name"] == "2025 Trip"
            assert body["backend"] == "xdg-desktop-portal"
            assert body["message"] is None
            assert calls == [("Pick Photos", str(tmp_path))]

            # Cancelled via runtime state override
            app.state.native_folder_picker = lambda **_kw: {
                "status": "cancelled",
                "backend": "xdg-desktop-portal",
            }
            resp_cancel = client.post("/api/fs/pick-directory", headers=headers)
            assert resp_cancel.status_code == 200
            cancel_body = resp_cancel.json()
            assert cancel_body["status"] == "cancelled"
            assert cancel_body["path"] is None
            assert cancel_body["suggested_name"] is None
            assert cancel_body["backend"] == "xdg-desktop-portal"

            # Unavailable via async injectable picker
            async def fake_unavailable(**_kw: Any) -> fs_routes.PickDirectoryResponse:
                return fs_routes.PickDirectoryResponse(
                    status="unavailable",
                    backend=None,
                    message="No GUI display available",
                )

            app.state.native_folder_picker = fake_unavailable
            resp_unavail = client.post("/api/fs/pick-directory", json={}, headers=headers)
            assert resp_unavail.status_code == 200
            unavail_body = resp_unavail.json()
            assert unavail_body["status"] == "unavailable"
            assert unavail_body["path"] is None
            assert unavail_body["suggested_name"] is None
            assert unavail_body["backend"] is None
            assert unavail_body["message"] == "No GUI display available"
    finally:
        db.close()


def test_browse_directory_listing_hidden_parent_quick_links_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "user_root"
    fake_home.mkdir()
    pictures = fake_home / "Pictures"
    pictures.mkdir()
    (pictures / "nested_album").mkdir()
    photos = fake_home / "photos"
    photos.mkdir()
    (fake_home / "Beta").mkdir()
    (fake_home / "alpha").mkdir()
    (fake_home / ".secret_dir").mkdir()
    (fake_home / "readme.txt").write_text("not a directory", encoding="utf-8")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(fs_routes, "detect_native_picker_backend", lambda: "xdg-desktop-portal")

    app, db = _make_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Default browse (no path) -> fake_home, hidden omitted, files omitted, sorted case-insensitively
            resp = client.get("/api/fs/browse")
            assert resp.status_code == 200
            data = resp.json()
            assert data["current_path"] == str(fake_home.resolve())
            assert data["parent_path"] == str(fake_home.resolve().parent)
            assert data["home_path"] == str(fake_home.resolve())
            assert data["native_picker_available"] is True

            names = [e["name"] for e in data["entries"]]
            assert names == ["alpha", "Beta", "photos", "Pictures"]
            assert all(e["is_dir"] is True for e in data["entries"])
            entries_by_name = {e["name"]: e for e in data["entries"]}
            assert entries_by_name["Pictures"]["has_children"] is True
            assert entries_by_name["Pictures"]["readable"] is True
            assert entries_by_name["alpha"]["has_children"] is False

            quick_labels = {q["label"]: q["path"] for q in data["quick_links"]}
            assert quick_labels["Home"] == str(fake_home.resolve())
            assert quick_labels["Pictures"] == str(pictures.resolve())
            assert quick_labels["Photos"] == str(photos.resolve())

            # show_hidden=true includes dotfiles
            resp_hidden = client.get("/api/fs/browse", params={"show_hidden": "true"})
            assert resp_hidden.status_code == 200
            hidden_names = [e["name"] for e in resp_hidden.json()["entries"]]
            assert ".secret_dir" in hidden_names

            # Filesystem root has parent_path == None
            root_path = str(Path("/").resolve())
            resp_root = client.get("/api/fs/browse", params={"path": root_path})
            assert resp_root.status_code == 200
            assert resp_root.json()["parent_path"] is None

            # Non-existent directory -> 404
            resp_missing = client.get(
                "/api/fs/browse",
                params={"path": str(fake_home / "does-not-exist")},
            )
            assert resp_missing.status_code == 404

            # File path (not a directory) -> 400
            resp_file = client.get(
                "/api/fs/browse",
                params={"path": str(fake_home / "readme.txt")},
            )
            assert resp_file.status_code == 400
    finally:
        db.close()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX non-root chmod permission test",
)
def test_browse_directory_handles_unreadable_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = tmp_path / "perm_root"
    parent.mkdir()
    locked = parent / "locked_dir"
    locked.mkdir()
    locked.chmod(0o000)

    monkeypatch.setattr(fs_routes, "detect_native_picker_backend", lambda: None)

    app, db = _make_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            resp = client.get("/api/fs/browse", params={"path": str(parent)})
            assert resp.status_code == 200
            body = resp.json()
            assert body["native_picker_available"] is False
            assert len(body["entries"]) == 1
            entry = body["entries"][0]
            assert entry["name"] == "locked_dir"
            assert entry["readable"] is False
            assert entry["has_children"] is False
    finally:
        locked.chmod(0o755)
        db.close()


def test_detect_native_picker_backend_on_this_machine() -> None:
    backend = fs_routes.detect_native_picker_backend()
    if sys.platform.startswith("linux") and (
        os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
    ):
        assert backend in {"xdg-desktop-portal", "zenity", "kdialog", "yad", "qarma"}
    else:
        assert backend is None or isinstance(backend, str)


def test_native_picker_cross_platform_detection_and_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chosen_dir = tmp_path / "family_photos"
    chosen_dir.mkdir()

    # 1. Headless Linux (no WAYLAND_DISPLAY / DISPLAY) -> None / unavailable
    monkeypatch.setattr(sys, "platform", "linux")
    assert fs_routes.detect_native_picker_backend(env={"PATH": "/usr/bin"}) is None
    res_headless = fs_routes.pick_directory_native(env={"PATH": "/usr/bin"})
    assert res_headless.status == "unavailable"

    # 2. Linux zenity fallback when portal unavailable
    monkeypatch.setattr(fs_routes, "_portal_file_chooser_available", lambda _env: False)
    monkeypatch.setattr(
        fs_routes.shutil,
        "which",
        lambda name, path=None: "/usr/bin/zenity" if name == "zenity" else None,
    )
    linux_env = {"WAYLAND_DISPLAY": "wayland-1", "PATH": "/usr/bin"}
    assert fs_routes.detect_native_picker_backend(env=linux_env) == "zenity"

    monkeypatch.setattr(
        fs_routes.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=a[0], returncode=0, stdout=f"{chosen_dir}\n", stderr=""
        ),
    )
    res_zenity = fs_routes.pick_directory_native(
        title="Choose Library",
        initial_path=str(tmp_path),
        env=linux_env,
    )
    assert res_zenity.status == "selected"
    assert res_zenity.path == str(chosen_dir.resolve())
    assert res_zenity.suggested_name == "Family Photos"
    assert res_zenity.backend == "zenity"

    # 3. Linux xdg-desktop-portal JSON parsing
    monkeypatch.setattr(fs_routes, "_portal_file_chooser_available", lambda _env: True)
    monkeypatch.setattr(fs_routes, "_find_portal_python", lambda _env: "/usr/bin/python3")
    monkeypatch.setattr(
        fs_routes.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=a[0],
            returncode=0,
            stdout=json.dumps({"status": "selected", "path": str(chosen_dir)}),
            stderr="",
        ),
    )
    assert fs_routes.detect_native_picker_backend(env=linux_env) == "xdg-desktop-portal"
    res_portal = fs_routes.pick_directory_native(title="Choose", env=linux_env)
    assert res_portal.status == "selected"
    assert res_portal.path == str(chosen_dir.resolve())
    assert res_portal.suggested_name == "Family Photos"
    assert res_portal.backend == "xdg-desktop-portal"

    # 4. macOS osascript detection + user cancel
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        fs_routes.shutil,
        "which",
        lambda name, path=None: "/usr/bin/osascript" if name == "osascript" else None,
    )
    assert fs_routes.detect_native_picker_backend(env={"PATH": "/usr/bin"}) == "osascript"
    monkeypatch.setattr(
        fs_routes.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=a[0],
            returncode=1,
            stdout="",
            stderr="execution error: User canceled. (-128)",
        ),
    )
    res_mac = fs_routes.pick_directory_native(env={"PATH": "/usr/bin"})
    assert res_mac.status == "cancelled"
    assert res_mac.backend == "osascript"

    # 5. Windows powershell detection
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        fs_routes.shutil,
        "which",
        lambda name, path=None: "C:\\Windows\\powershell.exe" if name == "powershell" else None,
    )
    assert fs_routes.detect_native_picker_backend(env={"PATH": "C:\\Windows"}) == "powershell"


def test_create_directory_endpoint_validation_and_creation(tmp_path: Path) -> None:
    app, db = _make_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Missing CSRF token must be rejected
            no_csrf = client.post(
                "/api/fs/mkdir",
                json={"parent_path": str(tmp_path), "name": "RAW Imports"},
            )
            assert no_csrf.status_code == 403

            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Valid new folder creation
            resp = client.post(
                "/api/fs/mkdir",
                headers=headers,
                json={"parent_path": str(tmp_path), "name": "RAW Imports"},
            )
            assert resp.status_code == 200
            data = resp.json()
            created = tmp_path / "RAW Imports"
            assert created.is_dir()
            assert data["name"] == "RAW Imports"
            assert data["path"] == str(created.resolve())

            # Duplicate returns 409 Conflict
            dup = client.post(
                "/api/fs/mkdir",
                headers=headers,
                json={"parent_path": str(tmp_path), "name": "RAW Imports"},
            )
            assert dup.status_code == 409

            # Path traversal / slashes rejected with 400
            for bad_name in ("../escape", "sub/nested", "sub\\nested", "..", "."):
                bad = client.post(
                    "/api/fs/mkdir",
                    headers=headers,
                    json={"parent_path": str(tmp_path), "name": bad_name},
                )
                assert bad.status_code == 400
    finally:
        db.close()
