"""Comprehensive tests for Phone Inbox & Smart Filing Engine (Migration 0012 + API + Filer)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mirrormere.api.routes import inbox as inbox_route
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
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


def _make_inbox_client(
    db: Database,
    *,
    trash_dir: Path | None = None,
    trash_fn=None,
) -> TestClient:
    app = FastAPI()
    app.state.db = db
    if trash_dir is not None:
        app.state.inbox_trash_dir = trash_dir
    if trash_fn is not None:
        app.state.inbox_trash_fn = trash_fn
    app.include_router(inbox_route.router)
    return TestClient(app)


def _insert_library(
    db: Database,
    name: str,
    root_path: Path,
    *,
    role: str = "main",
) -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO libraries (name, root_path, role, is_inbox)
            VALUES (?, ?, ?, ?)
            RETURNING id
            """,
            (name, str(root_path.resolve()), role, 1 if role == "inbox" else 0),
        ).fetchone()
        return int(row["id"])


def _write_photo_file(root: Path, rel_path: str, payload: bytes) -> tuple[Path, str, int]:
    full_path = root / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_bytes(payload)
    sha256 = hashlib.sha256(payload).hexdigest()
    return full_path, sha256, len(payload)


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    captured_at_utc: str = "2026-12-23T15:00:00Z",
    sha256: str | None = None,
    file_size: int = 2048,
    rating: int = 0,
    flag: str = "none",
    user_caption: str | None = None,
    status: str = "active",
    has_faces: int = 0,
    has_vlm: int = 0,
    has_parametric_edits: int = 0,
    has_generative_variants: int = 0,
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
                width, height, aspect_ratio, sha256,
                status, rating, flag, user_caption,
                has_faces, has_vlm, has_parametric_edits, has_generative_variants,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (
                ?, ?, ?, ?, ?, ?,
                'photo', 'image/jpeg', ?, 1700000000000000000,
                4000, 3000, 1.3333, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?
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
                file_size,
                sha256,
                status,
                rating,
                flag,
                user_caption,
                has_faces,
                has_vlm,
                has_parametric_edits,
                has_generative_variants,
                captured_at_utc,
                year,
                month,
                day,
            ),
        ).fetchone()
        aid = int(row["id"])
        assets_q.sync_asset_search_doc(conn, aid)
        return aid


def _ensure_model_config(conn: sqlite3.Connection, task_type: str, model_id: str) -> int:
    row = conn.execute(
        """
        SELECT id FROM ai_model_configs
        WHERE provider = 'onnx_local' AND model_id = ? AND task_type = ?
        """,
        (model_id, task_type),
    ).fetchone()
    if row is not None:
        return int(row["id"])
    cur = conn.execute(
        """
        INSERT INTO ai_model_configs (provider, model_id, task_type)
        VALUES ('onnx_local', ?, ?)
        RETURNING id
        """,
        (model_id, task_type),
    )
    return int(cur.fetchone()["id"])


def _attach_person(conn: sqlite3.Connection, asset_id: int, display_name: str) -> int:
    person = conn.execute(
        "SELECT id FROM people WHERE display_name = ?",
        (display_name,),
    ).fetchone()
    if person is None:
        cur = conn.execute(
            "INSERT INTO people (display_name, sort_name) VALUES (?, ?) RETURNING id",
            (display_name, display_name.lower()),
        )
        person_id = int(cur.fetchone()["id"])
    else:
        person_id = int(person["id"])

    mc_id = _ensure_model_config(conn, "face_embed", "buffalo_l")
    emb = b"\x00" * 2048
    conn.execute(
        """
        INSERT INTO face_detections (
            asset_id, model_config_id,
            bbox_x, bbox_y, bbox_w, bbox_h, landmarks_5pt_json,
            det_score, quality_score, embedding_f32,
            person_id, assignment_state, assignment_confidence
        )
        VALUES (?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.99, 0.9, ?, ?, 'user_confirmed', 0.98)
        """,
        (asset_id, mc_id, emb, person_id),
    )
    conn.execute("UPDATE assets SET has_faces = 1 WHERE id = ?", (asset_id,))
    return person_id


def _attach_location(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    city: str | None = None,
    admin1: str | None = None,
    country: str | None = "United States",
) -> None:
    parts = [p for p in (city, admin1, country) if p]
    display_path = ", ".join(parts) or "Unknown"
    conn.execute(
        """
        INSERT OR REPLACE INTO asset_locations (
            asset_id, country_name, admin1_name, city_name, display_path, source, confidence
        )
        VALUES (?, ?, ?, ?, ?, 'exif_gps', 1.0)
        """,
        (asset_id, country, admin1, city, display_path),
    )


def _attach_vlm(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    summary: str,
    tags: list[str],
    setting: str = "outdoor",
) -> None:
    mc_id = _ensure_model_config(conn, "vlm_tag", "qwen3.5-4b")
    conn.execute(
        """
        INSERT INTO vlm_annotations (
            asset_id, model_config_id, is_active, scene_summary,
            tags_json, subjects_json, setting, raw_response_json
        )
        VALUES (?, ?, 1, ?, ?, '[]', ?, '{}')
        """,
        (asset_id, mc_id, summary, json.dumps(tags), setting),
    )
    conn.execute("UPDATE assets SET has_vlm = 1 WHERE id = ?", (asset_id,))


def _attach_metadata(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    camera_make: str = "Apple",
    camera_model: str = "iPhone 16 Pro",
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO asset_metadata (
            asset_id, camera_make, camera_model, date_source,
            raw_exif_json, extractor_version
        )
        VALUES (?, ?, ?, 'exif_original', '{}', 'test')
        """,
        (asset_id, camera_make, camera_model),
    )


def _attach_proxy(conn: sqlite3.Connection, asset_id: int) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO asset_proxies (
            asset_id, tier, rel_path, format, width, height, byte_size, source_mtime_ns
        )
        VALUES (?, 'grid_640', ?, 'webp', 640, 480, 12000, 1700000000000000000)
        """,
        (asset_id, f"proxies/{asset_id}_grid.webp"),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_migration_0012_schema_and_indexes(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        with db.read_conn() as conn:
            ver = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = 12"
            ).fetchone()
            assert ver is not None

            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(libraries)").fetchall()
            }
            assert "role" in cols

            hist_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(inbox_filing_history)").fetchall()
            }
            assert {
                "id",
                "asset_id",
                "source_library_id",
                "source_rel_path",
                "target_library_id",
                "target_rel_path",
                "action",
                "trash_path",
                "created_at",
            }.issubset(hist_cols)

            indexes = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            assert "idx_libraries_role" in indexes
            assert "idx_inbox_filing_history_created" in indexes

        # CHECK constraint on libraries.role rejects invalid role
        with db.write_tx() as conn:
            try:
                conn.execute(
                    "INSERT INTO libraries (name, root_path, role) VALUES ('Bad', '/tmp/bad', 'other')"
                )
                raised = False
            except sqlite3.IntegrityError:
                raised = True
            assert raised
    finally:
        db.close()


def test_configure_inbox_library_and_enqueue_scan(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "photos"
        inbox_dir = tmp_path / "Camera Uploads"
        main_dir.mkdir()
        inbox_dir.mkdir()

        main_id = _insert_library(db, "Main Photos", main_dir, role="main")
        client = _make_inbox_client(db)

        # Initially only main library exists
        resp = client.get("/api/inbox/libraries")
        assert resp.status_code == 200
        body = resp.json()
        assert body["inbox_libraries"] == []
        assert len(body["main_libraries"]) == 1
        assert body["main_libraries"][0]["id"] == main_id
        assert body["main_libraries"][0]["role"] == "main"

        # Add a brand new inbox library with auto_scan=True
        create_resp = client.post(
            "/api/inbox/libraries",
            json={
                "root_path": str(inbox_dir),
                "name": "Phone Uploads",
                "role": "inbox",
                "auto_scan": True,
            },
        )
        assert create_resp.status_code == 200
        created = create_resp.json()
        assert created["role"] == "inbox"
        assert created["name"] == "Phone Uploads"
        assert created["root_path"] == str(inbox_dir.resolve())

        # Verify scan_dir job was enqueued and is_inbox was synced
        with db.read_conn() as conn:
            job = conn.execute(
                "SELECT job_type, lane, status FROM jobs WHERE dedupe_key = ?",
                (f"scan_dir:{created['id']}",),
            ).fetchone()
            assert job is not None
            assert job["job_type"] == "scan_dir"
            assert job["lane"] == "ingest_fast"
            assert job["status"] == "queued"

            lib_row = conn.execute(
                "SELECT role, is_inbox FROM libraries WHERE id = ?",
                (created["id"],),
            ).fetchone()
            assert lib_row["role"] == "inbox"
            assert int(lib_row["is_inbox"]) == 1

        # Toggle role via library_id back to main and then back to inbox
        toggle_resp = client.post(
            "/api/inbox/libraries",
            json={"library_id": created["id"], "role": "main", "auto_scan": False},
        )
        assert toggle_resp.status_code == 200
        assert toggle_resp.json()["role"] == "main"

        toggle_back = client.post(
            "/api/inbox/libraries",
            json={"library_id": created["id"], "role": "inbox", "auto_scan": False},
        )
        assert toggle_back.status_code == 200
        assert toggle_back.json()["role"] == "inbox"

        list_resp = client.get("/api/inbox/libraries")
        assert len(list_resp.json()["inbox_libraries"]) == 1
        assert len(list_resp.json()["main_libraries"]) == 1
    finally:
        db.close()


def test_inbox_items_event_grouping_and_exact_duplicate_detection(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "photos"
        inbox_dir = tmp_path / "Camera Uploads"
        main_id = _insert_library(db, "Photos", main_dir, role="main")
        inbox_id = _insert_library(db, "Camera Uploads", inbox_dir, role="inbox")

        dup_bytes = b"identical-camera-photo-bytes-12345"
        dup_sha = hashlib.sha256(dup_bytes).hexdigest()

        # Existing photo already filed in main library
        main_dup_id = _insert_asset(
            db,
            main_id,
            rel_path="2026/Kids/December 2026/IMG_1001.JPG",
            captured_at_utc="2026-12-23T14:00:00Z",
            sha256=dup_sha,
        )

        # Inbox Group 1 (2 photos 20 minutes apart on Dec 23 afternoon)
        a1 = _insert_asset(
            db,
            inbox_id,
            rel_path="IMG_1001.JPG",
            captured_at_utc="2026-12-23T14:00:00Z",
            sha256=dup_sha,
            has_parametric_edits=1,
        )
        a2 = _insert_asset(
            db,
            inbox_id,
            rel_path="IMG_1002.JPG",
            captured_at_utc="2026-12-23T14:20:00Z",
            sha256=hashlib.sha256(b"unique-photo-2").hexdigest(),
        )

        # Inbox Group 2 (>6 hours earlier, separate shoot)
        a3 = _insert_asset(
            db,
            inbox_id,
            rel_path="IMG_0900.JPG",
            captured_at_utc="2026-12-22T09:15:00Z",
            sha256=hashlib.sha256(b"unique-photo-3").hexdigest(),
        )

        with db.write_tx() as conn:
            for aid in (a1, a2, a3):
                _attach_proxy(conn, aid)
                _attach_metadata(conn, aid)
            _attach_person(conn, a1, "Alice")
            _attach_person(conn, a2, "Bob")
            _attach_location(conn, a1, city="Chicago", admin1="IL")
            _attach_location(conn, a2, city="Chicago", admin1="IL")
            _attach_vlm(conn, a1, summary="Kids at park", tags=["outdoor", "park"])
            _attach_location(conn, a3, city="Madison", admin1="WI")

        client = _make_inbox_client(db)
        # Empty library_id query param should work seamlessly (matches frontend URL shape)
        resp = client.get("/api/inbox/items?library_id=&limit=120&offset=0")
        assert resp.status_code == 200
        data = resp.json()

        assert data["total_items"] == 3
        assert data["has_more"] is False
        assert data["next_offset"] is None
        summary = data["indexed_summary"]
        assert summary["total"] == 3
        assert summary["thumbs_done"] == 3
        assert summary["exif_done"] == 3
        assert summary["faces_done"] == 2
        assert summary["vlm_done"] == 1
        assert summary["duplicates_in_main"] == 1

        # Two coherent shoot groups: Dec 23 (2 items) and Dec 22 (1 item)
        assert len(data["groups"]) == 2
        g_recent = data["groups"][0]
        assert g_recent["date_label"] == "2026-12-23"
        assert g_recent["location_label"] == "Chicago, IL"
        assert g_recent["item_count"] == 2
        assert set(g_recent["people_names"]) == {"Alice", "Bob"}
        assert "Chicago" in g_recent["title"]

        # Verify exact duplicate_in_main match on a1 and None on a2
        items_by_id = {item["asset"]["id"]: item for item in g_recent["items"]}
        assert items_by_id[a1]["duplicate_in_main"] == {
            "asset_id": main_dup_id,
            "rel_path": "2026/Kids/December 2026/IMG_1001.JPG",
            "match_type": "exact",
        }
        assert items_by_id[a1]["has_edits"] is True
        assert items_by_id[a1]["vlm_tags"] == ["outdoor", "park"]
        assert items_by_id[a2]["duplicate_in_main"] is None

        g_older = data["groups"][1]
        assert g_older["date_label"] == "2026-12-22"
        assert g_older["item_count"] == 1
        assert g_older["location_label"] == "Madison, WI"
    finally:
        db.close()


def test_smart_folder_suggestions_learn_patterns_and_propagate_consensus(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "photos"
        inbox_dir = tmp_path / "inbox"
        main_id = _insert_library(db, "Photos", main_dir, role="main")
        inbox_id = _insert_library(db, "Camera Uploads", inbox_dir, role="inbox")

        # Populate main library with learned history (zero hardcoded names in engine!):
        # Pattern 1: YYYY/Kids/Month YYYY contains Alice & Bob in home city Springfield
        hist_oct = _insert_asset(
            db,
            main_id,
            rel_path="2026/Kids/October 2026/P1.JPG",
            captured_at_utc="2026-10-10T10:00:00Z",
        )
        hist_nov1 = _insert_asset(
            db,
            main_id,
            rel_path="2026/Kids/November 2026/P2.JPG",
            captured_at_utc="2026-11-12T10:00:00Z",
        )
        hist_nov2 = _insert_asset(
            db,
            main_id,
            rel_path="2026/Kids/November 2026/P3.JPG",
            captured_at_utc="2026-11-15T10:00:00Z",
        )
        # More home-city photos so Springfield is detected as home city
        hist_home1 = _insert_asset(
            db,
            main_id,
            rel_path="2026/September 2026/H1.JPG",
            captured_at_utc="2026-09-04T12:00:00Z",
        )
        hist_home2 = _insert_asset(
            db,
            main_id,
            rel_path="2026/September 2026/H2.JPG",
            captured_at_utc="2026-09-05T12:00:00Z",
        )
        # Pattern 2: Existing trip folder for Seattle
        hist_trip = _insert_asset(
            db,
            main_id,
            rel_path="2026/Seattle August 2026/T1.JPG",
            captured_at_utc="2026-08-18T14:00:00Z",
        )

        with db.write_tx() as conn:
            for aid in (hist_oct, hist_nov1, hist_nov2):
                _attach_person(conn, aid, "Alice")
                _attach_person(conn, aid, "Bob")
                _attach_location(conn, aid, city="Springfield", admin1="IL")
                _attach_vlm(conn, aid, summary="Kids playing", tags=["family", "child", "play"])
            for aid in (hist_home1, hist_home2):
                _attach_location(conn, aid, city="Springfield", admin1="IL")
            _attach_location(conn, hist_trip, city="Seattle", admin1="WA")
            _attach_vlm(conn, hist_trip, summary="Waterfront", tags=["travel", "harbor"])

        # Now add Inbox photos to test all four suggestion behaviors:
        # 1) New December shoot: photo A has Alice & Bob; photo B (8 min later) has NO faces
        in_dec_kids_a = _insert_asset(
            db,
            inbox_id,
            rel_path="DEC_KIDS_1.JPG",
            captured_at_utc="2026-12-20T11:00:00Z",
        )
        in_dec_kids_b = _insert_asset(
            db,
            inbox_id,
            rel_path="DEC_KIDS_2.JPG",
            captured_at_utc="2026-12-20T11:08:00Z",
        )
        # 2) Photo from existing November 2026 with Alice -> should match existing folder
        in_nov_kids = _insert_asset(
            db,
            inbox_id,
            rel_path="NOV_KIDS.JPG",
            captured_at_utc="2026-11-28T16:00:00Z",
        )
        # 3) Trip photo in Denver (non-home city, no people) -> should propose 2026/Denver December 2026
        in_trip_denver = _insert_asset(
            db,
            inbox_id,
            rel_path="DENVER_TRIP.JPG",
            captured_at_utc="2026-12-05T13:00:00Z",
        )
        # 4) Generic photo with no faces/city -> chronological fallback 2026/December 2026
        in_generic = _insert_asset(
            db,
            inbox_id,
            rel_path="GENERIC.JPG",
            captured_at_utc="2026-12-12T08:30:00Z",
        )

        with db.write_tx() as conn:
            _attach_person(conn, in_dec_kids_a, "Alice")
            _attach_person(conn, in_dec_kids_a, "Bob")
            _attach_location(conn, in_dec_kids_a, city="Springfield", admin1="IL")
            _attach_location(conn, in_dec_kids_b, city="Springfield", admin1="IL")
            _attach_person(conn, in_nov_kids, "Alice")
            _attach_location(conn, in_trip_denver, city="Denver", admin1="CO")

        client = _make_inbox_client(db)
        resp = client.post(
            "/api/inbox/suggest-folders",
            json={
                "asset_ids": [
                    in_dec_kids_a,
                    in_dec_kids_b,
                    in_nov_kids,
                    in_trip_denver,
                    in_generic,
                ],
                "target_library_id": main_id,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["target_library_id"] == main_id
        assert "2026/Kids/October 2026" in body["existing_folders"]
        assert "2026/Kids/November 2026" in body["existing_folders"]

        by_id = {s["asset_id"]: s for s in body["suggestions"]}

        # Learned recurring pattern -> new month folder!
        assert by_id[in_dec_kids_a]["suggested_folder"] == "2026/Kids/December 2026"
        assert by_id[in_dec_kids_a]["is_new_folder"] is True
        assert by_id[in_dec_kids_a]["confidence"] > 0.6

        # Event-group consensus propagated to un-faced sibling photo in same 6h shoot!
        assert by_id[in_dec_kids_b]["suggested_folder"] == "2026/Kids/December 2026"
        assert by_id[in_dec_kids_b]["is_new_folder"] is True

        # Existing month folder matched directly (is_new_folder=False)
        assert by_id[in_nov_kids]["suggested_folder"] == "2026/Kids/November 2026"
        assert by_id[in_nov_kids]["is_new_folder"] is False

        # Non-home trip city proposes trip folder matching learned convention
        assert by_id[in_trip_denver]["suggested_folder"] == "2026/Denver December 2026"
        assert by_id[in_trip_denver]["is_new_folder"] is True

        # Generic photo falls back cleanly to YYYY/Month YYYY
        assert by_id[in_generic]["suggested_folder"] == "2026/December 2026"
        assert by_id[in_generic]["is_new_folder"] is True
    finally:
        db.close()


def test_atomic_catalog_preserving_file_collision_and_normalization(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "photos"
        inbox_dir = tmp_path / "Camera Uploads"
        main_id = _insert_library(db, "Photos", main_dir, role="main")
        inbox_id = _insert_library(db, "Camera Uploads", inbox_dir, role="inbox")

        # Pre-existing file at target folder to verify collision-safe suffix (_02)
        existing_payload = b"existing-precious-main-photo-do-not-overwrite"
        existing_dest, _, _ = _write_photo_file(
            main_dir, "2026/Kids/December 2026/IMG_5000.JPG", existing_payload
        )

        # Inbox photo 1: collides with IMG_5000.JPG, has rich catalog annotations & edits
        payload1 = b"new-inbox-photo-1-with-edits-and-faces"
        src1, sha1, sz1 = _write_photo_file(inbox_dir, "IMG_5000.JPG", payload1)
        aid1 = _insert_asset(
            db,
            inbox_id,
            rel_path="IMG_5000.JPG",
            captured_at_utc="2026-12-23T17:30:45Z",
            sha256=sha1,
            file_size=sz1,
            rating=5,
            flag="pick",
            user_caption="Favorite holiday shot",
            has_parametric_edits=1,
            has_generative_variants=1,
        )

        # Inbox photo 2: test optional normalize_filename=True
        payload2 = b"new-inbox-photo-2-normalized"
        src2, sha2, sz2 = _write_photo_file(inbox_dir, "PXL_9999.jpg", payload2)
        aid2 = _insert_asset(
            db,
            inbox_id,
            rel_path="PXL_9999.jpg",
            captured_at_utc="2026-12-23T08:05:09Z",
            sha256=sha2,
            file_size=sz2,
        )

        # Main library photo to verify strict inbox-only source check
        main_src, main_sha, main_sz = _write_photo_file(
            main_dir, "2026/Existing/KEEP.JPG", b"already-in-main"
        )
        main_asset_id = _insert_asset(
            db,
            main_id,
            rel_path="2026/Existing/KEEP.JPG",
            sha256=main_sha,
            file_size=main_sz,
        )

        # Attach full first-class catalog metadata to aid1 (must survive move intact!)
        with db.write_tx() as conn:
            _attach_metadata(conn, aid1, camera_make="Apple", camera_model="iPhone 16 Pro")
            _attach_metadata(conn, aid2, camera_make="Google", camera_model="Pixel 9 Pro")
            _attach_proxy(conn, aid1)
            _attach_person(conn, aid1, "Alice")
            _attach_location(conn, aid1, city="Chicago", admin1="IL")
            _attach_vlm(conn, aid1, summary="Holiday smiles", tags=["holiday", "portrait"])

            # Edit stack, variant, OCR, and embeddings
            conn.execute(
                """
                INSERT INTO asset_edit_stacks (asset_id, version, is_active, recipe_json)
                VALUES (?, 1, 1, '{"exposure_ev": 0.4}')
                """,
                (aid1,),
            )
            conn.execute(
                """
                INSERT INTO asset_variants (
                    asset_id, variant_type, rel_path, format, width, height, byte_size, sha256, status
                )
                VALUES (?, 'rendered_export', 'variants/v1.png', 'png', 4000, 3000, 9999, ?, 'accepted')
                """,
                (aid1, sha1),
            )
            conn.execute(
                """
                INSERT INTO asset_ocr (asset_id, full_text, blocks_json, model_version, updated_at)
                VALUES (?, 'HAPPY HOLIDAYS', '[]', 'ppocr-v4', '2026-12-23T18:00:00Z')
                """,
                (aid1,),
            )
            txt_mc = _ensure_model_config(conn, "text_embed", "bge-small")
            conn.execute(
                """
                INSERT INTO vec_text_embeddings (
                    asset_id, embedding, library_id, captured_year, media_type, model_config_id
                )
                VALUES (?, ?, ?, 2026, 'photo', ?)
                """,
                (aid1, struct.pack("384f", *([0.1] * 384)), inbox_id, txt_mc),
            )
            conn.execute(
                """
                INSERT INTO vec_image_embeddings (
                    asset_id, library_id, captured_year, media_type, embedding
                )
                VALUES (?, ?, 2026, 'photo', ?)
                """,
                (aid1, inbox_id, struct.pack("512f", *([0.2] * 512))),
            )

        client = _make_inbox_client(db)
        resp = client.post(
            "/api/inbox/file",
            json={
                "normalize_filenames": False,
                "items": [
                    {
                        "asset_id": aid1,
                        "target_library_id": main_id,
                        "target_folder": "2026/Kids/December 2026",
                    },
                    {
                        "asset_id": aid2,
                        "target_library_id": main_id,
                        "target_folder": "2026/December 2026",
                        "normalize_filename": True,
                    },
                    # Security checks: traversal, absolute path, main-source, inbox-target
                    {
                        "asset_id": aid1,
                        "target_library_id": main_id,
                        "target_folder": "../outside",
                    },
                    {
                        "asset_id": main_asset_id,
                        "target_library_id": main_id,
                        "target_folder": "2026/Other",
                    },
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["moved_count"] == 2
        assert body["failed_count"] == 2

        res0, res1, res2, res3 = body["results"]
        # Photo 1 got collision-safe _02 filename and preserved original bytes + pre-existing file
        assert res0["status"] == "moved"
        assert res0["target_rel_path"] == "2026/Kids/December 2026/IMG_5000_02.JPG"
        assert not src1.exists()
        assert existing_dest.read_bytes() == existing_payload
        moved1 = main_dir / "2026/Kids/December 2026/IMG_5000_02.JPG"
        assert moved1.read_bytes() == payload1

        # Photo 2 was normalized using YYYYMMDD-HHMMSS_<SanitizedCamera>.ext
        assert res1["status"] == "moved"
        assert res1["target_rel_path"] == "2026/December 2026/20261223-080509_Pixel_9_Pro.jpg"
        assert not src2.exists()
        assert (main_dir / res1["target_rel_path"]).read_bytes() == payload2

        # Guardrails blocked traversal & main-library source
        assert res2["status"] == "failed"
        assert ".." in (res2["error"] or "")
        assert res3["status"] == "failed"
        assert main_src.exists()

        # Verify ZERO re-indexing: same asset.id with every single child row intact!
        with db.read_conn() as conn:
            row1 = conn.execute("SELECT * FROM assets WHERE id = ?", (aid1,)).fetchone()
            assert row1 is not None
            assert int(row1["library_id"]) == main_id
            assert row1["rel_path"] == "2026/Kids/December 2026/IMG_5000_02.JPG"
            assert row1["dir_path"] == "2026/Kids/December 2026"
            assert row1["filename"] == "IMG_5000_02.JPG"
            assert int(row1["rating"]) == 5
            assert row1["flag"] == "pick"
            assert row1["user_caption"] == "Favorite holiday shot"
            assert row1["sha256"] == sha1

            assert conn.execute(
                "SELECT COUNT(*) FROM asset_edit_stacks WHERE asset_id = ?", (aid1,)
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM asset_variants WHERE asset_id = ?", (aid1,)
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM face_detections WHERE asset_id = ?", (aid1,)
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM vlm_annotations WHERE asset_id = ?", (aid1,)
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT full_text FROM asset_ocr WHERE asset_id = ?", (aid1,)
            ).fetchone()["full_text"] == "HAPPY HOLIDAYS"
            assert conn.execute(
                "SELECT library_id FROM vec_text_embeddings WHERE asset_id = ?", (aid1,)
            ).fetchone()["library_id"] == main_id
            assert conn.execute(
                "SELECT library_id FROM vec_image_embeddings WHERE asset_id = ?", (aid1,)
            ).fetchone()["library_id"] == main_id

            # Search doc updated with new path
            sdoc = conn.execute(
                "SELECT path_text FROM asset_search_docs WHERE asset_id = ?", (aid1,)
            ).fetchone()
            assert "IMG_5000_02.JPG" in sdoc["path_text"]

            # History recorded
            hist = conn.execute(
                "SELECT * FROM inbox_filing_history WHERE asset_id = ? AND action = 'moved'",
                (aid1,),
            ).fetchone()
            assert hist is not None
            assert int(hist["source_library_id"]) == inbox_id
            assert hist["source_rel_path"] == "IMG_5000.JPG"
            assert int(hist["target_library_id"]) == main_id
            assert hist["target_rel_path"] == "2026/Kids/December 2026/IMG_5000_02.JPG"
    finally:
        db.close()


def test_safe_inbox_only_trash_guardrails_and_freedesktop_trash(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "photos"
        inbox_dir = tmp_path / "Camera Uploads"
        fake_trash_dir = tmp_path / "isolated_trash"
        main_id = _insert_library(db, "Photos", main_dir, role="main")
        inbox_id = _insert_library(db, "Camera Uploads", inbox_dir, role="inbox")

        main_file, main_sha, main_sz = _write_photo_file(
            main_dir, "2026/Precious/FAMILY.JPG", b"precious-main-file"
        )
        main_asset_id = _insert_asset(
            db,
            main_id,
            rel_path="2026/Precious/FAMILY.JPG",
            sha256=main_sha,
            file_size=main_sz,
        )

        dud_file, dud_sha, dud_sz = _write_photo_file(
            inbox_dir, "IMG_BLURRY.JPG", b"blurry-pocket-shot"
        )
        dud_asset_id = _insert_asset(
            db,
            inbox_id,
            rel_path="IMG_BLURRY.JPG",
            sha256=dud_sha,
            file_size=dud_sz,
        )

        client = _make_inbox_client(db, trash_dir=fake_trash_dir)

        # 1) Reject confirm=False with HTTP 400
        unconfirmed = client.post(
            "/api/inbox/trash",
            json={"asset_ids": [dud_asset_id], "confirm": False},
        )
        assert unconfirmed.status_code == 400
        assert dud_file.exists()

        # 2) Mixed batch with main asset + inbox asset: main asset MUST be refused, inbox trashed!
        confirmed = client.post(
            "/api/inbox/trash",
            json={"asset_ids": [main_asset_id, dud_asset_id], "confirm": True},
        )
        assert confirmed.status_code == 200
        body = confirmed.json()
        assert body["trashed_count"] == 1
        assert body["failed_count"] == 1

        by_id = {r["asset_id"]: r for r in body["results"]}
        # Main library photo untouched on disk & active in DB
        assert by_id[main_asset_id]["status"] == "failed"
        assert "inbox" in (by_id[main_asset_id]["error"] or "").lower()
        assert main_file.exists()
        assert main_file.read_bytes() == b"precious-main-file"

        # Inbox dud safely moved to isolated Freedesktop Trash with .trashinfo
        assert by_id[dud_asset_id]["status"] == "trashed"
        trash_path = Path(by_id[dud_asset_id]["trash_path"])
        assert not dud_file.exists()
        assert trash_path.is_file()
        assert trash_path.read_bytes() == b"blurry-pocket-shot"
        info_file = fake_trash_dir / "info" / f"{trash_path.name}.trashinfo"
        assert info_file.is_file()
        info_text = info_file.read_text(encoding="utf-8")
        assert "[Trash Info]" in info_text
        assert "DeletionDate=" in info_text

        # DB updated and logged to inbox_filing_history; inbox overview now has 0 items
        with db.read_conn() as conn:
            dud_row = conn.execute(
                "SELECT status FROM assets WHERE id = ?", (dud_asset_id,)
            ).fetchone()
            assert dud_row["status"] != "active"

            main_row = conn.execute(
                "SELECT status FROM assets WHERE id = ?", (main_asset_id,)
            ).fetchone()
            assert main_row["status"] == "active"

            hist = conn.execute(
                "SELECT * FROM inbox_filing_history WHERE asset_id = ? AND action = 'trashed'",
                (dud_asset_id,),
            ).fetchone()
            assert hist is not None
            assert hist["trash_path"] == str(trash_path)

        overview = client.get("/api/inbox/items").json()
        assert overview["total_items"] == 0
    finally:
        db.close()


def test_inbox_pagination_trash_fn_and_empty_main_suggestions(tmp_path: Path) -> None:
    db = _setup_db(tmp_path)
    try:
        main_dir = tmp_path / "empty_main"
        inbox_dir = tmp_path / "inbox"
        main_id = _insert_library(db, "Empty Main", main_dir, role="main")
        inbox_id = _insert_library(db, "Inbox", inbox_dir, role="inbox")

        ids: list[int] = []
        for idx in range(3):
            f_path, f_sha, f_sz = _write_photo_file(
                inbox_dir, f"SHOT_{idx}.JPG", f"photo-bytes-{idx}".encode()
            )
            assert f_path.is_file()
            ids.append(
                _insert_asset(
                    db,
                    inbox_id,
                    rel_path=f"SHOT_{idx}.JPG",
                    captured_at_utc=f"2026-12-2{idx + 1}T12:00:00Z",
                    sha256=f_sha,
                    file_size=f_sz,
                )
            )

        trashed_calls: list[Path] = []

        def _fake_trash(path: Path) -> str:
            trashed_calls.append(path)
            path.unlink()
            return f"/virtual/trash/{path.name}"

        client = _make_inbox_client(db, trash_fn=_fake_trash)

        # Pagination check
        p1 = client.get(f"/api/inbox/items?library_id={inbox_id}&limit=2&offset=0").json()
        assert p1["total_items"] == 3
        assert p1["has_more"] is True
        assert p1["next_offset"] == 2
        assert sum(g["item_count"] for g in p1["groups"]) == 2

        p2 = client.get(f"/api/inbox/items?library_id={inbox_id}&limit=2&offset=2").json()
        assert p2["has_more"] is False
        assert p2["next_offset"] is None
        assert sum(g["item_count"] for g in p2["groups"]) == 1

        # Empty main library + omitted target_library_id auto-picks main_id & proposes YYYY/Month YYYY
        sug = client.post("/api/inbox/suggest-folders", json={"asset_ids": [ids[0]]})
        assert sug.status_code == 200
        sug_body = sug.json()
        assert sug_body["target_library_id"] == main_id
        assert sug_body["existing_folders"] == []
        assert sug_body["suggestions"][0]["suggested_folder"] == "2026/December 2026"
        assert sug_body["suggestions"][0]["is_new_folder"] is True

        # File endpoint blocks absolute target_folder and inbox->inbox moves
        bad_file = client.post(
            "/api/inbox/file",
            json={
                "items": [
                    {
                        "asset_id": ids[0],
                        "target_library_id": main_id,
                        "target_folder": "/etc/evil",
                    },
                    {
                        "asset_id": ids[0],
                        "target_library_id": inbox_id,
                        "target_folder": "2026/Sub",
                    },
                ]
            },
        ).json()
        assert bad_file["moved_count"] == 0
        assert bad_file["failed_count"] == 2

        # Injectable trash_fn handles trash cleanly
        tr = client.post(
            "/api/inbox/trash",
            json={"asset_ids": [ids[0]], "confirm": True},
        ).json()
        assert tr["trashed_count"] == 1
        assert tr["results"][0]["trash_path"] == "/virtual/trash/SHOT_0.JPG"
        assert len(trashed_calls) == 1
    finally:
        db.close()

