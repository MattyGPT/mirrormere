"""Tests for read-only folder hierarchy tree and index-backed folder asset browsing."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.routes import folders as folders_route
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import folders as folders_q


def _setup_db(tmp_path: Path) -> Database:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    folders_q.clear_folder_tree_cache()
    return db


def _make_folders_client(db: Database) -> TestClient:
    app = FastAPI()
    app.state.db = db
    app.include_router(folders_route.router)
    return TestClient(app)


def _insert_library(db: Database, name: str, root_path: str) -> int:
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
            (name, root_path),
        ).fetchone()
        return int(row["id"])


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    captured_at_utc: str = "2024-06-15T12:00:00Z",
    status: str = "active",
    primary_asset_id: int | None = None,
    duration_ms: int | None = None,
    rating: int = 0,
    flag: str = "none",
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    year = int(captured_at_utc[:4])
    month = int(captured_at_utc[5:7])
    day = int(captured_at_utc[8:10])
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, duration_ms,
                status, primary_asset_id, rating, flag,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 2048, 1700000000000000000,
                    4000, 3000, 1.3333, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                duration_ms,
                status,
                primary_asset_id,
                rating,
                flag,
                captured_at_utc,
                year,
                month,
                day,
            ),
        ).fetchone()
        return int(row["id"])


def test_folder_tree_counts_covers_and_exclusion(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        lib_main = _insert_library(db, "Photos", "/catalog/photos")
        lib_empty = _insert_library(db, "Archive", "/catalog/archive")

        # Root direct photo (older)
        root_old = _insert_asset(
            db,
            lib_main,
            rel_path="root_pic.jpg",
            captured_at_utc="2020-01-01T10:00:00Z",
        )
        # Deeply nested folders with intermediate nodes that have 0 direct assets
        april_photo = _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/IMG_001.jpg",
            captured_at_utc="2021-04-10T14:00:00Z",
        )
        april_newest = _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/IMG_002.jpg",
            captured_at_utc="2021-04-20T18:30:00Z",
        )
        # Video newer than photo inside same folder: photo still wins cover preference
        _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/CLIP_003.mp4",
            media_type="video",
            mime_type="video/mp4",
            duration_ms=9500,
            captured_at_utc="2021-04-25T18:30:00Z",
        )
        # Video-only folder falls back to video as cover
        video_only = _insert_asset(
            db,
            lib_main,
            rel_path="2021/Videos Only/movie.mp4",
            media_type="video",
            mime_type="video/mp4",
            duration_ms=30000,
            captured_at_utc="2021-08-01T12:00:00Z",
        )
        # Non-active and secondary paired assets MUST be excluded
        _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/deleted.jpg",
            status="missing",
            captured_at_utc="2025-01-01T00:00:00Z",
        )
        _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/hidden.jpg",
            status="hidden_in_app",
            captured_at_utc="2025-01-02T00:00:00Z",
        )
        _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/ignored.jpg",
            status="ignored",
            captured_at_utc="2025-01-03T00:00:00Z",
        )
        _insert_asset(
            db,
            lib_main,
            rel_path="2021/Kids/April 2021/IMG_001.MOV",
            media_type="live_photo_motion",
            mime_type="video/quicktime",
            primary_asset_id=april_photo,
            captured_at_utc="2025-01-04T00:00:00Z",
        )

        with db.read_conn() as conn:
            tree = folders_q.get_folder_tree(conn)

        assert len(tree.libraries) == 2
        photos_root, archive_root = tree.libraries

        assert photos_root.library_id == lib_main
        assert photos_root.library_name == "Photos"
        assert photos_root.root_path == "/catalog/photos"
        assert photos_root.direct_count == 1
        assert photos_root.total_count == 5
        # Newest photo across entire library is april_newest (beats root_old and videos)
        assert photos_root.cover_asset_id == april_newest

        assert len(photos_root.children) == 1
        node_2021 = photos_root.children[0]
        assert node_2021.path == "2021"
        assert node_2021.name == "2021"
        assert node_2021.direct_count == 0
        assert node_2021.total_count == 4
        assert node_2021.cover_asset_id == april_newest

        assert [c.name for c in node_2021.children] == ["Kids", "Videos Only"]
        kids_node = node_2021.children[0]
        assert kids_node.path == "2021/Kids"
        assert kids_node.direct_count == 0
        assert kids_node.total_count == 3
        assert kids_node.cover_asset_id == april_newest

        april_node = kids_node.children[0]
        assert april_node.path == "2021/Kids/April 2021"
        assert april_node.name == "April 2021"
        assert april_node.direct_count == 3
        assert april_node.total_count == 3
        assert april_node.cover_asset_id == april_newest

        vid_node = node_2021.children[1]
        assert vid_node.direct_count == 1
        assert vid_node.total_count == 1
        assert vid_node.cover_asset_id == video_only

        # Empty library still appears cleanly
        assert archive_root.library_id == lib_empty
        assert archive_root.direct_count == 0
        assert archive_root.total_count == 0
        assert archive_root.cover_asset_id is None
        assert archive_root.children == []

        # Cache hit returns identical object; inserting a new asset invalidates cache
        with db.read_conn() as conn:
            tree_cached = folders_q.get_folder_tree(conn)
        assert tree_cached is tree

        newest_root = _insert_asset(
            db,
            lib_main,
            rel_path="brand_new.jpg",
            captured_at_utc="2026-01-01T00:00:00Z",
        )
        with db.read_conn() as conn:
            tree_refreshed = folders_q.get_folder_tree(conn)
        assert tree_refreshed is not tree
        assert tree_refreshed.libraries[0].direct_count == 2
        assert tree_refreshed.libraries[0].total_count == 6
        assert tree_refreshed.libraries[0].cover_asset_id == newest_root
        assert root_old != newest_root
    finally:
        db.close()


def test_folder_assets_prefix_safety_special_chars_and_subfolders(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        lib_id = _insert_library(db, "Photos", "/catalog/photos")

        root_a = _insert_asset(db, lib_id, rel_path="root.jpg", captured_at_utc="2024-01-01T10:00:00Z")
        kids_direct = _insert_asset(
            db,
            lib_id,
            rel_path="2021/Kids/direct.jpg",
            captured_at_utc="2024-01-02T10:00:00Z",
        )
        kids_nested = _insert_asset(
            db,
            lib_id,
            rel_path="2021/Kids/April 2021/nested.jpg",
            captured_at_utc="2024-01-03T10:00:00Z",
        )
        # Sibling prefix traps that a naive LIKE or bad upper bound could accidentally match!
        _insert_asset(db, lib_id, rel_path="2021/Kids2/trap1.jpg", captured_at_utc="2024-01-04T10:00:00Z")
        _insert_asset(db, lib_id, rel_path="2021/Kids_extra/trap2.jpg", captured_at_utc="2024-01-05T10:00:00Z")
        _insert_asset(db, lib_id, rel_path="2021/Kids 2/trap3.jpg", captured_at_utc="2024-01-06T10:00:00Z")
        _insert_asset(db, lib_id, rel_path="2021/Kids-old/trap4.jpg", captured_at_utc="2024-01-07T10:00:00Z")

        # Special wildcard characters (%, _, spaces) in folder names
        pct_direct = _insert_asset(
            db,
            lib_id,
            rel_path="Trips/100% Fun_Trip/beach.jpg",
            captured_at_utc="2024-02-01T10:00:00Z",
        )
        pct_nested = _insert_asset(
            db,
            lib_id,
            rel_path="Trips/100% Fun_Trip/Day 1/sunset.jpg",
            captured_at_utc="2024-02-02T10:00:00Z",
        )
        # Distractor folder that would match SQL LIKE 'Trips/100% Fun_Trip/%' if unescaped!
        _insert_asset(
            db,
            lib_id,
            rel_path="Trips/1000 FunXTrip/distractor.jpg",
            captured_at_utc="2024-02-03T10:00:00Z",
        )

        with db.read_conn() as conn:
            # 1. Library root include_subfolders=False -> only root.jpg
            root_only = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="",
                include_subfolders=False,
            )
            assert root_only.total == 1
            assert [item.id for item in root_only.items] == [root_a]

            # 2. Library root include_subfolders=True -> all 10 active assets
            all_lib = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="",
                include_subfolders=True,
            )
            assert all_lib.total == 10

            # 3. 2021/Kids include_subfolders=True -> ONLY kids_direct + kids_nested (no sibling traps!)
            kids_all = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="2021/Kids",
                include_subfolders=True,
            )
            assert kids_all.total == 2
            assert [item.id for item in kids_all.items] == [kids_nested, kids_direct]

            # 4. 2021/Kids include_subfolders=False -> ONLY kids_direct
            kids_direct_only = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="/2021/Kids/",
                include_subfolders=False,
            )
            assert kids_direct_only.total == 1
            assert [item.id for item in kids_direct_only.items] == [kids_direct]

            # 5. Folder with %, _, and spaces NEVER matches distractor
            pct_all = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="Trips/100% Fun_Trip",
                include_subfolders=True,
            )
            assert pct_all.total == 2
            assert [item.id for item in pct_all.items] == [pct_nested, pct_direct]

            pct_direct_only = folders_q.list_folder_assets(
                conn,
                library_id=lib_id,
                folder_path="Trips/100% Fun_Trip",
                include_subfolders=False,
            )
            assert pct_direct_only.total == 1
            assert [item.id for item in pct_direct_only.items] == [pct_direct]
    finally:
        db.close()


def test_folder_assets_sorting_pagination_and_http_routes(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        lib_id = _insert_library(db, "Photos", "/catalog/photos")

        a_mid = _insert_asset(
            db,
            lib_id,
            rel_path="Album/b_photo.jpg",
            captured_at_utc="2023-05-02T12:00:00Z",
            rating=4,
            flag="pick",
        )
        a_old = _insert_asset(
            db,
            lib_id,
            rel_path="Album/C_photo.jpg",
            captured_at_utc="2023-05-01T12:00:00Z",
        )
        a_new = _insert_asset(
            db,
            lib_id,
            rel_path="Album/a_clip.mp4",
            media_type="video",
            mime_type="video/mp4",
            duration_ms=14500,
            captured_at_utc="2023-05-03T12:00:00Z",
        )
        # Soft-deleted / missing item should not appear
        _insert_asset(
            db,
            lib_id,
            rel_path="Album/z_missing.jpg",
            status="missing",
            captured_at_utc="2023-05-04T12:00:00Z",
        )

        with _make_folders_client(db) as client:
            # GET /api/folders/tree
            tree_resp = client.get("/api/folders/tree")
            assert tree_resp.status_code == 200
            tree_body = tree_resp.json()
            assert len(tree_body["libraries"]) == 1
            assert tree_body["libraries"][0]["total_count"] == 3
            assert tree_body["libraries"][0]["children"][0]["name"] == "Album"
            assert tree_body["libraries"][0]["children"][0]["cover_asset_id"] == a_mid

            # Newest sort + pagination
            p1 = client.get(
                "/api/folders/assets",
                params={
                    "library_id": lib_id,
                    "folder_path": "Album",
                    "sort": "newest",
                    "limit": 2,
                    "offset": 0,
                },
            )
            assert p1.status_code == 200
            d1 = p1.json()
            assert d1["total"] == 3
            assert d1["has_more"] is True
            assert d1["next_offset"] == 2
            assert [item["id"] for item in d1["items"]] == [a_new, a_mid]
            # Verify AssetSummary shape matches Timeline/Loupe
            assert d1["items"][0]["micro_url"] == f"/media/proxy/{a_new}/micro_320"
            assert d1["items"][0]["grid_url"] == f"/media/proxy/{a_new}/grid_640"
            assert d1["items"][0]["duration_sec"] == 14.5
            assert d1["items"][1]["rating"] == 4
            assert d1["items"][1]["flag"] == "pick"

            p2 = client.get(
                "/api/folders/assets",
                params={
                    "library_id": lib_id,
                    "folder_path": "Album",
                    "sort": "newest",
                    "limit": 2,
                    "offset": 2,
                },
            ).json()
            assert p2["total"] == 3
            assert p2["has_more"] is False
            assert p2["next_offset"] is None
            assert [item["id"] for item in p2["items"]] == [a_old]

            # Oldest sort
            oldest = client.get(
                "/api/folders/assets",
                params={"library_id": lib_id, "folder_path": "Album", "sort": "oldest"},
            ).json()
            assert [item["id"] for item in oldest["items"]] == [a_old, a_mid, a_new]

            # Filename A-Z case-insensitive sort
            by_name = client.get(
                "/api/folders/assets",
                params={"library_id": lib_id, "folder_path": "Album", "sort": "filename"},
            ).json()
            assert [item["id"] for item in by_name["items"]] == [a_new, a_mid, a_old]

            # Unknown library -> 404
            not_found = client.get("/api/folders/assets", params={"library_id": 99999})
            assert not_found.status_code == 404

            # Path traversal -> 400
            bad_path = client.get(
                "/api/folders/assets",
                params={"library_id": lib_id, "folder_path": "../secret"},
            )
            assert bad_path.status_code == 400
    finally:
        db.close()


def test_folders_router_wired_into_full_create_app(tmp_path: Path) -> None:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    folders_q.clear_folder_tree_cache()
    try:
        lib_id = _insert_library(db, "Photos", "/catalog/photos")
        asset_id = _insert_asset(
            db,
            lib_id,
            rel_path="2025/Wired/photo.jpg",
            captured_at_utc="2025-09-01T10:00:00Z",
        )
        app = create_app(
            config=cfg,
            db=db,
            theme_dir=tmp_path / "no-theme",
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
        )
        with TestClient(app) as client:
            tree = client.get("/api/folders/tree")
            assert tree.status_code == 200
            assert tree.json()["libraries"][0]["total_count"] == 1

            assets_resp = client.get(
                "/api/folders/assets",
                params={"library_id": lib_id, "folder_path": "2025/Wired"},
            )
            assert assets_resp.status_code == 200
            body = assets_resp.json()
            assert body["total"] == 1
            assert body["items"][0]["id"] == asset_id
    finally:
        db.close()
