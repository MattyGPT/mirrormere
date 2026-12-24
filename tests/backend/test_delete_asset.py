"""Tests for deleting assets from disk via POST /api/assets/{asset_id}/delete."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mirrormere.api.events import EventHub
from mirrormere.api.routes import assets as assets_route
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q


def _setup_db(tmp_path: Path) -> Database:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return db


def _make_client(db: Database, *, trash_dir: Path) -> tuple[TestClient, list[tuple[str, dict]]]:
    app = FastAPI()
    hub = EventHub()
    published: list[tuple[str, dict]] = []
    orig_publish = hub.publish

    def _capture(event: str, data: dict) -> None:
        published.append((event, data))
        orig_publish(event, data)

    hub.publish = _capture  # type: ignore[method-assign]
    app.state.db = db
    app.state.event_hub = hub
    app.state.asset_trash_dir = trash_dir
    app.include_router(assets_route.router)
    return TestClient(app), published


def _insert_library(db: Database, root_path: Path, *, role: str = "main") -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO libraries (name, root_path, role, is_inbox)
            VALUES (?, ?, ?, ?)
            RETURNING id
            """,
            ("TestLib", str(root_path.resolve()), role, 1 if role == "inbox" else 0),
        ).fetchone()
        return int(row["id"])


def _insert_asset(
    db: Database,
    library_id: int,
    root: Path,
    rel_path: str,
    *,
    payload: bytes = b"fake-jpeg-bytes",
    create_file: bool = True,
    media_type: str = "photo",
    primary_asset_id: int | None = None,
    burst_group_id: int | None = None,
    sharpness_score: float | None = None,
) -> tuple[int, Path]:
    full_path = root / rel_path
    if create_file:
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_bytes(payload)
    sha256 = hashlib.sha256(payload).hexdigest()
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    mime_type = "video/quicktime" if media_type == "live_photo_motion" else "image/jpeg"
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, sha256,
                captured_at_utc, captured_year, captured_month, captured_day,
                primary_asset_id, burst_group_id, sharpness_score
            )
            VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, 1000,
                4000, 3000, 1.3333, ?,
                '2026-12-24T12:00:00Z', 2026, 12, 24,
                ?, ?, ?
            )
            RETURNING id
            """,
            (
                library_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext.lower(),
                media_type,
                mime_type,
                len(payload),
                sha256,
                primary_asset_id,
                burst_group_id,
                sharpness_score,
            ),
        ).fetchone()
        asset_id = int(row["id"])
        assets_q.sync_asset_search_doc(conn, asset_id)
    return asset_id, full_path


def test_delete_requires_confirm_true(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    asset_id, file_path = _insert_asset(db, lib_id, lib_root, "2026/sample.jpg")
    client, _ = _make_client(db, trash_dir=tmp_path / "Trash")

    resp = client.post(f"/api/assets/{asset_id}/delete", json={"confirm": False})
    assert resp.status_code == 400
    assert file_path.exists()


def test_delete_moves_file_to_trash_and_cleans_catalog(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    trash_dir = tmp_path / "Trash"
    lib_id = _insert_library(db, lib_root)

    # Create a 2-shot burst + Live Photo companion + queued job
    with db.write_tx() as conn:
        bg_row = conn.execute(
            """
            INSERT INTO burst_groups (
                library_id, started_at_utc, ended_at_utc, frame_count,
                representative_asset_id, best_asset_id
            )
            VALUES (?, '2026-12-24T12:00:00Z', '2026-12-24T12:00:01Z', 2, NULL, NULL)
            RETURNING id
            """,
            (lib_id,),
        ).fetchone()
        bg_id = int(bg_row["id"])

    a1_id, a1_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/IMG_001.jpg",
        payload=b"shot-1",
        burst_group_id=bg_id,
        sharpness_score=90.0,
    )
    a2_id, a2_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/IMG_002.jpg",
        payload=b"shot-2",
        burst_group_id=bg_id,
        sharpness_score=50.0,
    )
    live_id, live_path = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/IMG_001.mov",
        payload=b"live-motion-clip",
        media_type="live_photo_motion",
        primary_asset_id=a1_id,
    )
    with db.write_tx() as conn:
        conn.execute(
            "UPDATE burst_groups SET representative_asset_id = ?, best_asset_id = ? WHERE id = ?",
            (a1_id, a1_id, bg_id),
        )
        conn.execute(
            """
            INSERT INTO jobs (lane, job_type, dedupe_key, asset_id, payload_json, status)
            VALUES ('vlm_local', 'vlm_tag', 'vlm_tag:test', ?, '{}', 'queued')
            """,
            (a1_id,),
        )

    client, published = _make_client(db, trash_dir=trash_dir)

    resp = client.post(
        f"/api/assets/{a1_id}/delete",
        json={"confirm": True, "mode": "trash", "include_paired_files": True},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["asset_id"] == a1_id
    assert body["mode"] == "trash"
    assert set(body["deleted_asset_ids"]) == {a1_id, live_id}
    assert body["already_missing"] is False
    assert not a1_path.exists()
    assert not live_path.exists()
    assert a2_path.exists()

    # Both files landed in Freedesktop Trash
    assert len(body["trash_paths"]) == 2
    for tp in body["trash_paths"]:
        assert Path(tp).exists()
        assert Path(tp).is_relative_to(trash_dir)

    # DB state cleaned up cleanly
    with db.read_conn() as conn:
        s1 = conn.execute("SELECT status, burst_group_id FROM assets WHERE id = ?", (a1_id,)).fetchone()
        s_live = conn.execute("SELECT status FROM assets WHERE id = ?", (live_id,)).fetchone()
        s2 = conn.execute("SELECT status, burst_group_id FROM assets WHERE id = ?", (a2_id,)).fetchone()
        assert s1["status"] == "ignored"
        assert s1["burst_group_id"] is None
        assert s_live["status"] == "ignored"
        assert s2["status"] == "active"
        # Only 1 member left -> burst group dissolved cleanly
        assert s2["burst_group_id"] is None
        assert conn.execute("SELECT COUNT(*) FROM burst_groups WHERE id = ?", (bg_id,)).fetchone()[0] == 0
        # Search docs removed
        assert conn.execute("SELECT COUNT(*) FROM asset_search_docs WHERE asset_id = ?", (a1_id,)).fetchone()[0] == 0
        # Queued job cancelled
        j_status = conn.execute("SELECT status FROM jobs WHERE asset_id = ?", (a1_id,)).fetchone()["status"]
        assert j_status == "cancelled"

    # SSE event published
    assert any(ev == "asset_deleted" and data["asset_id"] == a1_id for ev, data in published)


def test_delete_permanent_mode_unlinks_without_trash(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    trash_dir = tmp_path / "Trash"
    lib_id = _insert_library(db, lib_root)
    asset_id, file_path = _insert_asset(db, lib_id, lib_root, "2026/permanent.jpg")
    client, _ = _make_client(db, trash_dir=trash_dir)

    resp = client.post(
        f"/api/assets/{asset_id}/delete",
        json={"confirm": True, "mode": "permanent"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "permanent"
    assert body["trash_paths"] == []
    assert not file_path.exists()
    assert not (trash_dir / "files").exists()


def test_delete_handles_already_missing_file_gracefully(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    asset_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "2026/ghost.jpg",
        create_file=False,
    )
    client, _ = _make_client(db, trash_dir=tmp_path / "Trash")

    resp = client.post(
        f"/api/assets/{asset_id}/delete",
        json={"confirm": True, "mode": "trash"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["already_missing"] is True
    assert body["deleted_asset_ids"] == [asset_id]
    with db.read_conn() as conn:
        assert conn.execute("SELECT status FROM assets WHERE id = ?", (asset_id,)).fetchone()["status"] == "ignored"


def test_delete_blocks_path_traversal(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    outside = tmp_path / "secret.txt"
    outside.write_text("do-not-delete")
    lib_id = _insert_library(db, lib_root)
    asset_id, _ = _insert_asset(
        db,
        lib_id,
        lib_root,
        "../secret.txt",
        create_file=False,
    )
    client, _ = _make_client(db, trash_dir=tmp_path / "Trash")

    resp = client.post(
        f"/api/assets/{asset_id}/delete",
        json={"confirm": True, "mode": "permanent"},
    )
    assert resp.status_code == 400
    assert outside.exists()
