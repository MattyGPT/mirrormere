"""Tests for ignoring and restoring Phone Inbox items."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import inbox as inbox_q
from mirrormere.db.queries import libraries as libs_q


def _seed_inbox_asset(conn, library_id: int, filename: str, captured: str) -> int:
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, status, file_size, mtime_ns, captured_at_utc,
            captured_year, captured_month, captured_day
        )
        VALUES (?, ?, '', ?, ?, '.jpg', 'photo', 'image/jpeg', 'active', 1024, 1, ?, 2026, 12, 28)
        RETURNING id
        """,
        (library_id, filename, filename, Path(filename).stem, captured),
    )
    return int(cur.fetchone()["id"])


def test_inbox_ignore_unignore_and_ignore_all(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    db = Database(db_path)
    db.migrate()

    inbox_dir = tmp_path / "inbox"
    main_dir = tmp_path / "main"
    inbox_dir.mkdir()
    main_dir.mkdir()

    with db.write_tx() as conn:
        inbox_lib = inbox_q.configure_inbox_library(
            conn, root_path=str(inbox_dir), name="Phone Uploads", role="inbox"
        )
        inbox_q.configure_inbox_library(
            conn, root_path=str(main_dir), name="Main Photos", role="main"
        )
        a1 = _seed_inbox_asset(conn, inbox_lib["id"], "IMG_001.jpg", "2026-12-28T10:00:00Z")
        a2 = _seed_inbox_asset(conn, inbox_lib["id"], "IMG_002.jpg", "2026-12-28T10:05:00Z")
        a3 = _seed_inbox_asset(conn, inbox_lib["id"], "IMG_003.jpg", "2026-12-29T12:00:00Z")

    cfg = BootstrapConfig(
        data_dir=tmp_path,
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    app = create_app(config=cfg, db=db)
    client = TestClient(app)
    csrf = client.get("/api/bootstrap").json()["csrf_token"]
    headers = {"X-Mirrormere-CSRF": csrf}

    # Initial inbox has 3 items, 0 ignored
    res = client.get("/api/inbox/items").json()
    assert res["total_items"] == 3
    assert res["ignored_count"] == 0

    # Ignore 1 item -> active drops to 2, ignored_count = 1, nav library asset_count drops to 2
    ign = client.post("/api/inbox/ignore", json={"asset_ids": [a1]}, headers=headers).json()
    assert ign["count"] == 1
    assert ign["ignored_count"] == 1

    res = client.get("/api/inbox/items").json()
    assert res["total_items"] == 2
    assert res["ignored_count"] == 1
    with db.read_conn() as conn:
        libs = libs_q.list_libraries(conn)
        inbox_out = next(lib for lib in libs if lib.id == inbox_lib["id"])
        assert inbox_out.asset_count == 2

    # show_ignored=true shows only the ignored item
    res_ign = client.get("/api/inbox/items?show_ignored=true").json()
    assert res_ign["total_items"] == 1
    assert res_ign["ignored_count"] == 1
    assert res_ign["groups"][0]["items"][0]["asset"]["id"] == a1

    # Ignore all remaining inbox items
    ign_all = client.post("/api/inbox/ignore", json={"ignore_all": True}, headers=headers).json()
    assert ign_all["count"] == 2
    assert ign_all["ignored_count"] == 3

    res_empty = client.get("/api/inbox/items").json()
    assert res_empty["total_items"] == 0
    assert res_empty["ignored_count"] == 3
    assert res_empty["groups"] == []

    # Restore one item back to active Inbox
    unign = client.post("/api/inbox/unignore", json={"asset_ids": [a2, a3]}, headers=headers).json()
    assert unign["count"] == 2
    assert unign["ignored_count"] == 1

    res_restored = client.get("/api/inbox/items").json()
    assert res_restored["total_items"] == 2
    assert res_restored["ignored_count"] == 1
