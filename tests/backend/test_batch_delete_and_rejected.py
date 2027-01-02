"""Offline tests for Batch Delete, Delete All Rejected, sidecar safety, and folder flag filtering."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate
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


def _seed_shoot(tmp_path: Path) -> tuple[Database, BootstrapConfig, int, Path]:
    db, cfg = _make_env(tmp_path)
    lib_dir = tmp_path / "raw_shoots"
    shoot_a = lib_dir / "2027" / "Recital"
    shoot_b = lib_dir / "2027" / "Park"
    shoot_a.mkdir(parents=True, exist_ok=True)
    shoot_b.mkdir(parents=True, exist_ok=True)

    # Shoot A: 2 rejected RAWs, 1 picked RAW, plus RAW+JPEG pair where only RAW is rejected
    (shoot_a / "DSC0001.ARW").write_bytes(b"ARW-RAW-1" * 100)
    (shoot_a / "DSC0001.ARW.xmp").write_text("<x:xmpmeta/>", encoding="utf-8")
    (shoot_a / "DSC0001.ARW.dop").write_text("Sidecar={}", encoding="utf-8")
    (shoot_a / "DSC0002.ARW").write_bytes(b"ARW-RAW-2" * 120)
    (shoot_a / "DSC0002.xmp").write_text("<x:xmpmeta/>", encoding="utf-8")
    (shoot_a / "DSC0003.ARW").write_bytes(b"ARW-KEEP-3" * 80)

    # Paired RAW+JPEG sharing stem DSC0004:
    # - DSC0004.ARW.xmp belongs ONLY to the RAW (should be deleted)
    # - DSC0004.xmp is shared by stem (MUST survive if DSC0004.JPG survives!)
    (shoot_a / "DSC0004.ARW").write_bytes(b"ARW-PAIR-4" * 90)
    (shoot_a / "DSC0004.JPG").write_bytes(b"\xff\xd8\xff\xe0" + b"JPEG-PAIR-4" * 50)
    (shoot_a / "DSC0004.ARW.xmp").write_text("<x:xmpmeta raw='1'/>", encoding="utf-8")
    (shoot_a / "DSC0004.xmp").write_text("<x:xmpmeta shared='1'/>", encoding="utf-8")

    # Shoot B: 1 rejected RAW in a separate folder
    (shoot_b / "DSC0099.ARW").write_bytes(b"ARW-OTHER-FOLDER" * 70)

    with db.write_tx() as conn:
        lib = libs_q.create_library(conn, LibraryCreate(name="RAW Shoots", root_path=str(lib_dir)))
    reconcile_library(db, lib.id)

    with db.write_tx() as conn:
        conn.execute(
            "UPDATE assets SET flag = 'reject' WHERE filename IN ('DSC0001.ARW', 'DSC0002.ARW', 'DSC0004.ARW', 'DSC0099.ARW')"
        )
        conn.execute("UPDATE assets SET flag = 'pick' WHERE filename IN ('DSC0003.ARW', 'DSC0004.JPG')")

    return db, cfg, lib.id, lib_dir


def test_batch_delete_selection_trash_and_sidecar_protection(tmp_path: Path) -> None:
    db, cfg, lib_id, lib_dir = _seed_shoot(tmp_path)
    trash_dir = tmp_path / "xdg_trash"
    app = create_app(db=db, config=cfg)
    app.state.asset_trash_dir = trash_dir
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    with db.read_conn() as rconn:
        rows = {
            r["filename"]: int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets WHERE status = 'active'").fetchall()
        }

    # Add a hidden replaced-original vault backup for DSC0001 to verify cleanup on delete
    backup_dir = cfg.data_dir / "replaced_originals" / str(rows["DSC0001.ARW"])
    backup_dir.mkdir(parents=True, exist_ok=True)
    (backup_dir / "orig.arw").write_bytes(b"backup")

    target_ids = [rows["DSC0001.ARW"], rows["DSC0004.ARW"]]

    # 1. Confirm guard refuses confirm=false
    r_guard = client.post(
        "/api/assets/batch-delete",
        json={"asset_ids": target_ids, "confirm": False, "mode": "trash"},
        headers=headers,
    )
    assert r_guard.status_code == 400

    # 2. Preview with include_paired_files=False, include_sidecars=True:
    #    deletes ONLY DSC0001.ARW + DSC0004.ARW and their owned sidecars (3: DSC0001.ARW.xmp,
    #    DSC0001.ARW.dop, DSC0004.ARW.xmp), while preserving paired DSC0004.JPG and shared DSC0004.xmp!
    r_prev = client.post(
        "/api/assets/batch-delete/preview",
        json={
            "asset_ids": target_ids,
            "include_paired_files": False,
            "include_sidecars": True,
        },
        headers=headers,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["total_assets"] == 2
    assert prev["raw_count"] == 2
    assert prev["companion_count"] == 0
    assert prev["sidecar_count"] == 3
    assert prev["total_bytes"] > 0

    # 3. Execute Trash delete (keeping paired JPEG)
    r_del = client.post(
        "/api/assets/batch-delete",
        json={
            "asset_ids": target_ids,
            "confirm": True,
            "mode": "trash",
            "include_paired_files": False,
            "include_sidecars": True,
        },
        headers=headers,
    )
    assert r_del.status_code == 200
    body = r_del.json()
    assert body["deleted_count"] == 2
    assert set(body["deleted_asset_ids"]) == set(target_ids)
    assert body["deleted_sidecars_count"] == 3
    assert body["failed_count"] == 0
    assert body["freed_bytes"] > 0
    assert len(body["trash_paths"]) >= 2

    shoot_a = lib_dir / "2027" / "Recital"
    # Deleted files are gone from original folder and present in XDG Trash
    assert not (shoot_a / "DSC0001.ARW").exists()
    assert not (shoot_a / "DSC0001.ARW.xmp").exists()
    assert not (shoot_a / "DSC0001.ARW.dop").exists()
    assert not (shoot_a / "DSC0004.ARW").exists()
    assert not (shoot_a / "DSC0004.ARW.xmp").exists()
    assert (trash_dir / "files" / "DSC0001.ARW").is_file()
    assert (trash_dir / "files" / "DSC0004.ARW").is_file()

    # Shared stem sidecar DSC0004.xmp and surviving paired JPEG MUST remain untouched AND promoted!
    assert (shoot_a / "DSC0004.JPG").is_file()
    assert (shoot_a / "DSC0004.xmp").is_file()
    # Backup vault folder pruned
    assert not backup_dir.exists()

    # DB marks deleted assets ignored and promotes surviving DSC0004.JPG to primary_asset_id IS NULL
    with db.read_conn() as rconn:
        asset_rows = {
            r["filename"]: (r["status"], r["primary_asset_id"])
            for r in rconn.execute("SELECT filename, status, primary_asset_id FROM assets").fetchall()
        }
    assert asset_rows["DSC0001.ARW"][0] == "ignored"
    assert asset_rows["DSC0004.ARW"][0] == "ignored"
    assert asset_rows["DSC0004.JPG"] == ("active", None)

    # Folder assets API reports remaining rejected count accurately
    r_folder = client.get(
        "/api/folders/assets",
        params={"library_id": lib_id, "folder_path": "2027/Recital", "flag": "reject"},
    )
    assert r_folder.status_code == 200
    fbody = r_folder.json()
    assert fbody["rejected_count"] == 1
    assert fbody["total"] == 1
    assert [it["filename"] for it in fbody["items"]] == ["DSC0002.ARW"]


def test_batch_delete_all_rejected_scoped_to_folder_permanent(tmp_path: Path) -> None:
    db, cfg, lib_id, lib_dir = _seed_shoot(tmp_path)
    app = create_app(db=db, config=cfg)
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    # Check folder listing without flag filter still returns exact rejected_count
    # (4 top-level photos in Recital because DSC0004.JPG is stacked under primary DSC0004.ARW)
    r_all = client.get(
        "/api/folders/assets",
        params={"library_id": lib_id, "folder_path": "2027/Recital"},
    )
    assert r_all.status_code == 200
    assert r_all.json()["rejected_count"] == 3
    assert r_all.json()["total"] == 4

    # Preview all rejected strictly inside 2027/Recital (must NOT touch 2027/Park/DSC0099.ARW)
    # With include_paired_files=True (default), DSC0004's paired JPEG + all 5 sidecars are included.
    r_prev = client.post(
        "/api/assets/batch-delete/preview",
        json={
            "rejected_only": True,
            "library_id": lib_id,
            "folder_path": "2027/Recital",
            "include_subfolders": False,
        },
        headers=headers,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["total_assets"] == 3
    assert prev["raw_count"] == 3
    assert prev["companion_count"] == 1
    assert prev["sidecar_count"] == 5

    # Permanently delete all rejected in 2027/Recital (including paired DSC0004.JPG)
    r_del = client.post(
        "/api/assets/batch-delete",
        json={
            "rejected_only": True,
            "library_id": lib_id,
            "folder_path": "2027/Recital",
            "include_subfolders": False,
            "confirm": True,
            "mode": "permanent",
        },
        headers=headers,
    )
    assert r_del.status_code == 200
    body = r_del.json()
    assert body["deleted_count"] == 4  # 3 rejected RAWs + 1 paired DSC0004.JPG
    assert body["deleted_sidecars_count"] == 5
    assert body["mode"] == "permanent"
    assert body["trash_paths"] == []

    shoot_a = lib_dir / "2027" / "Recital"
    shoot_b = lib_dir / "2027" / "Park"
    assert not (shoot_a / "DSC0001.ARW").exists()
    assert not (shoot_a / "DSC0002.ARW").exists()
    assert not (shoot_a / "DSC0002.xmp").exists()
    assert not (shoot_a / "DSC0004.ARW").exists()
    assert not (shoot_a / "DSC0004.JPG").exists()
    assert not (shoot_a / "DSC0004.xmp").exists()
    # Keeper in Recital + rejected file in Park MUST survive
    assert (shoot_a / "DSC0003.ARW").is_file()
    assert (shoot_b / "DSC0099.ARW").is_file()


def test_batch_delete_blocked_in_read_only_mode(tmp_path: Path) -> None:
    db, cfg, lib_id, _ = _seed_shoot(tmp_path)
    app = create_app(db=db, config=cfg)
    app.state.read_only_mode = True
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    r = client.post(
        "/api/assets/batch-delete",
        json={"rejected_only": True, "library_id": lib_id, "confirm": True, "mode": "trash"},
        headers=headers,
    )
    assert r.status_code == 503


def test_list_assets_rejected_count_and_mixed_selection_rejected_only_delete(tmp_path: Path) -> None:
    db, cfg, lib_id, lib_dir = _seed_shoot(tmp_path)
    app = create_app(db=db, config=cfg)
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {CSRF_HEADER: csrf}

    # GET /api/assets returns live rejected_count=4 even when browsing All or Picks
    r_all = client.get("/api/assets", params={"library_id": lib_id})
    assert r_all.status_code == 200
    assert r_all.json()["rejected_count"] == 4

    r_picks = client.get("/api/assets", params={"library_id": lib_id, "flag": "pick"})
    assert r_picks.status_code == 200
    assert r_picks.json()["total_count"] == 1
    assert r_picks.json()["rejected_count"] == 4

    with db.read_conn() as rconn:
        by_name = {
            r["filename"]: int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets WHERE status = 'active'").fetchall()
        }

    mixed_ids = [by_name["DSC0001.ARW"], by_name["DSC0003.ARW"]]

    # Mixed selection preview reports both total_assets=2 and rejected_count=1
    r_prev = client.post(
        "/api/assets/batch-delete/preview",
        json={"asset_ids": mixed_ids, "rejected_only": False},
        headers=headers,
    )
    assert r_prev.status_code == 200
    p = r_prev.json()
    assert p["total_assets"] == 2
    assert p["rejected_count"] == 1
    assert p["rejected_asset_ids"] == [by_name["DSC0001.ARW"]]

    # Deleting with asset_ids + rejected_only=True deletes ONLY DSC0001.ARW and preserves DSC0003.ARW
    r_del = client.post(
        "/api/assets/batch-delete",
        json={"asset_ids": mixed_ids, "rejected_only": True, "confirm": True, "mode": "permanent"},
        headers=headers,
    )
    assert r_del.status_code == 200
    body = r_del.json()
    assert body["deleted_count"] == 1
    assert body["deleted_asset_ids"] == [by_name["DSC0001.ARW"]]

    shoot_a = lib_dir / "2027" / "Recital"
    assert not (shoot_a / "DSC0001.ARW").exists()
    assert (shoot_a / "DSC0003.ARW").is_file()

    r_after = client.get("/api/assets", params={"library_id": lib_id})
    assert r_after.json()["rejected_count"] == 3
