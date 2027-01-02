"""Offline tests for Commit Edits to File, Restore Original Backup, Batch Commit, and replace_original stack reset."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate, ParametricRecipe
from mirrormere.worker.handlers.scanner import reconcile_library


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()
    return db, cfg


def _write_jpeg(path: Path, size: tuple[int, int] = (320, 200), rgb: tuple[int, int, int] = (80, 110, 140)) -> bytes:
    arr = np.full((size[1], size[0], 3), rgb, dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="JPEG", quality=92)
    return path.read_bytes()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_commit_edits_to_file_zero_double_bake_and_restore_original(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_dir = tmp_path / "photos"
    jpg_path = lib_dir / "IMG_1001.JPG"
    orig_bytes = _write_jpeg(jpg_path, size=(320, 200), rgb=(70, 90, 110))
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()

    with db.write_tx() as conn:
        lib = libs_q.create_library(conn, LibraryCreate(name="Main", root_path=str(lib_dir)))
    reconcile_library(db, lib.id)

    with db.read_conn() as rconn:
        asset_id = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])

    app = create_app(db=db, config=cfg)
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    # 1. Refused without confirm=true
    r_no_confirm = client.post(
        f"/api/assets/{asset_id}/commit-edits",
        json={"confirm": False},
        headers=headers,
    )
    assert r_no_confirm.status_code == 400

    # 2. Refused when no active edits exist
    r_empty = client.post(
        f"/api/assets/{asset_id}/commit-edits",
        json={"confirm": True},
        headers=headers,
    )
    assert r_empty.status_code == 400

    # 3. Save crop + exposure edits
    put_res = client.put(
        f"/api/assets/{asset_id}/edits",
        json={
            "recipe": ParametricRecipe(
                exposure_ev=0.8,
                crop_x=0.0,
                crop_y=0.0,
                crop_w=0.5,
                crop_h=0.5,
            ).model_dump()
        },
        headers=headers,
    )
    assert put_res.status_code == 200

    # 4. Commit edits directly to file (with safety backup)
    commit_res = client.post(
        f"/api/assets/{asset_id}/commit-edits",
        json={"confirm": True, "keep_backup": True, "quality": 95},
        headers=headers,
    )
    assert commit_res.status_code == 200, commit_res.text
    cdata = commit_res.json()
    assert cdata["filename"] == "IMG_1001.JPG"
    assert cdata["width"] == 160
    assert cdata["height"] == 100
    assert cdata["has_original_backup"] is True
    assert cdata["active_stack"] is None
    assert cdata["edit_proxy_rev"] >= 1

    # No sibling copy created, no asset_variants row created
    assert sorted(p.name for p in lib_dir.iterdir()) == ["IMG_1001.JPG"]
    with Image.open(jpg_path) as im:
        assert im.size == (160, 100)
    assert _sha256(jpg_path) != orig_sha

    # Active edit stack is reset to None & has_parametric_edits == 0 (zero double-bake!)
    edits_after = client.get(f"/api/assets/{asset_id}/edits").json()
    assert edits_after["active_stack"] is None
    assert edits_after["variants"] == []
    assert edits_after["has_original_backup"] is True
    assert edits_after["original_backup_bytes"] == len(orig_bytes)

    with db.read_conn() as rconn:
        arow = rconn.execute(
            "SELECT has_parametric_edits, width, height FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()
        assert int(arow["has_parametric_edits"]) == 0
        assert int(arow["width"]) == 160
        assert int(arow["height"]) == 100

    # 5. Second commit preserves the TRUE untouched camera original in the backup vault
    client.put(
        f"/api/assets/{asset_id}/edits",
        json={"recipe": ParametricRecipe(contrast=20.0).model_dump()},
        headers=headers,
    )
    commit2 = client.post(
        f"/api/assets/{asset_id}/commit-edits",
        json={"confirm": True, "keep_backup": True},
        headers=headers,
    )
    assert commit2.status_code == 200
    assert Path(commit2.json()["backup_path"]).read_bytes() == orig_bytes

    # 6. Restore Original brings back exact untouched original bytes & dimensions
    restore_res = client.post(
        f"/api/assets/{asset_id}/restore-original",
        headers=headers,
    )
    assert restore_res.status_code == 200, restore_res.text
    rdata = restore_res.json()
    assert rdata["width"] == 320
    assert rdata["height"] == 200
    assert jpg_path.read_bytes() == orig_bytes

    edits_restored = client.get(f"/api/assets/{asset_id}/edits").json()
    assert edits_restored["has_original_backup"] is False
    assert edits_restored["active_stack"] is None


def test_batch_commit_edits_commits_jpegs_and_skips_raws_and_unedited(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_dir = tmp_path / "shoot"
    jpg_edited = lib_dir / "A_EDITED.JPG"
    jpg_unedited = lib_dir / "B_UNEDITED.JPG"
    raw_file = lib_dir / "C_RAW.ARW"
    _write_jpeg(jpg_edited, size=(200, 150), rgb=(90, 90, 90))
    _write_jpeg(jpg_unedited, size=(200, 150), rgb=(120, 120, 120))
    raw_file.write_bytes(b"FAKE_SONY_ARW_HEADER_BYTES" * 16)

    with db.write_tx() as conn:
        lib = libs_q.create_library(conn, LibraryCreate(name="Shoot", root_path=str(lib_dir)))
    reconcile_library(db, lib.id)

    with db.read_conn() as rconn:
        rows = {
            str(r["filename"]): int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
        }
    edited_id = rows["A_EDITED.JPG"]
    unedited_id = rows["B_UNEDITED.JPG"]
    raw_id = rows["C_RAW.ARW"]

    # Give edits to both the JPEG and the RAW
    with db.write_tx() as wconn:
        edits_q.save_edit_stack(wconn, edited_id, ParametricRecipe(exposure_ev=0.5), source="user")
        edits_q.save_edit_stack(wconn, raw_id, ParametricRecipe(exposure_ev=0.5), source="user")

    app = create_app(db=db, config=cfg)
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    # Batch commit with keep_backup=False
    resp = client.post(
        "/api/assets/batch-commit-edits",
        json={
            "asset_ids": [edited_id, unedited_id, raw_id],
            "confirm": True,
            "keep_backup": False,
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["committed_count"] == 1
    assert data["committed_asset_ids"] == [edited_id]
    assert data["skipped_count"] == 2
    skipped_ids = {item["asset_id"] for item in data["skipped"]}
    assert skipped_ids == {unedited_id, raw_id}

    # Edited JPEG stack reset & no backup written since keep_backup=False
    ed = client.get(f"/api/assets/{edited_id}/edits").json()
    assert ed["active_stack"] is None
    assert ed["has_original_backup"] is False
    # RAW untouched on disk
    assert raw_file.read_bytes() == b"FAKE_SONY_ARW_HEADER_BYTES" * 16
