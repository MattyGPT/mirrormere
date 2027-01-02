"""Comprehensive tests for Phase 1 multi-token/semantic folder search and atomic folder moves."""

from __future__ import annotations

import errno
import json
import os
import struct
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.routes import folders as folders_route
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import folders as folders_q
from mirrormere.worker.handlers import folder_mover


def _setup_env(tmp_path: Path) -> tuple[BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    folders_q.clear_folder_tree_cache()
    return cfg, db


def _insert_library(db: Database, name: str, root_path: Path) -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
            (name, str(root_path)),
        ).fetchone()
        return int(row["id"])


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    root_path: Path | None = None,
    content: bytes | None = None,
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    is_raw: int = 0,
    captured_at_utc: str = "2025-06-15T12:00:00Z",
    status: str = "active",
    primary_asset_id: int | None = None,
    rating: int = 0,
    flag: str = "none",
    color_label: str | None = None,
    is_favorite: int = 0,
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "")
    year = int(captured_at_utc[:4])
    month = int(captured_at_utc[5:7])
    day = int(captured_at_utc[8:10])

    file_size = 2048
    mtime_ns = 1_700_000_000_000_000_000
    inode: int | None = None
    dev_id: int | None = None
    if root_path is not None:
        disk_path = root_path / rel_path
        disk_path.parent.mkdir(parents=True, exist_ok=True)
        disk_path.write_bytes(content if content is not None else f"img:{rel_path}".encode())
        st = disk_path.stat()
        file_size = int(st.st_size)
        mtime_ns = int(st.st_mtime_ns)
        inode = int(st.st_ino)
        dev_id = int(st.st_dev)

    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns, dev_id, inode,
                width, height, aspect_ratio, is_raw,
                status, primary_asset_id, rating, flag, color_label, is_favorite, user_caption,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    4000, 3000, 1.3333, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?)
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
                file_size,
                mtime_ns,
                dev_id,
                inode,
                is_raw,
                status,
                primary_asset_id,
                rating,
                flag,
                color_label,
                is_favorite,
                user_caption,
                captured_at_utc,
                year,
                month,
                day,
            ),
        ).fetchone()
        aid = int(row["id"])
        assets_q.sync_asset_search_doc(conn, aid)
        return aid


def _null_embedder(_text: str) -> None:
    return None


class _SpySemanticEmbedder:
    """Deterministic orthogonal-concept embedder that counts calls to verify caching."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str) -> np.ndarray:
        self.calls.append(text)
        low = text.lower()
        # 6-dim concept space: [birthday, evie, ocean/beach, christmas, mountains, tax]
        vec = np.zeros(6, dtype=np.float32)
        if any(k in low for k in ("birthday", "bday", "party", "cake", "celebration")):
            vec[0] += 1.0
        if "evie" in low:
            vec[1] += 1.0
        if any(k in low for k in ("maui", "coast", "ocean", "beach", "vacation", "getaway")):
            vec[2] += 1.0
        if any(k in low for k in ("christmas", "xmas", "holiday", "santa")):
            vec[3] += 1.0
        if any(k in low for k in ("alps", "mountain", "ski", "hiking")):
            vec[4] += 1.0
        if any(k in low for k in ("tax", "receipt", "invoice")):
            vec[5] += 1.0
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 0.0 else vec


class _RecordingEventHub:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))


# ---------------------------------------------------------------------------
# PART 1: Multi-Token Fuzzy & Semantic Folder Search Tests
# ---------------------------------------------------------------------------


def test_folder_search_evies_birthday_multitoken_apostrophe_and_fuzzy(tmp_path: Path) -> None:
    _, db = _setup_env(tmp_path)
    try:
        lib_photos = _insert_library(db, "Family Photos", tmp_path / "photos")
        lib_archive = _insert_library(db, "Archive", tmp_path / "archive")

        evie_cover = _insert_asset(
            db,
            lib_photos,
            rel_path="2025/Evie's 11th birthday/IMG_001.jpg",
            captured_at_utc="2025-05-12T15:00:00Z",
        )
        _insert_asset(
            db,
            lib_photos,
            rel_path="2025/Evie's 11th birthday/Cake/IMG_002.jpg",
            captured_at_utc="2025-05-12T14:00:00Z",
        )
        _insert_asset(
            db,
            lib_photos,
            rel_path="2024/SummerTrip-Italy_2024/colosseum.jpg",
            captured_at_utc="2024-07-04T11:00:00Z",
        )
        _insert_asset(
            db,
            lib_photos,
            rel_path="2024/Café Paris/croissant.jpg",
            captured_at_utc="2024-08-01T09:00:00Z",
        )
        _insert_asset(
            db,
            lib_archive,
            rel_path="2020/Tax Receipts/w2.jpg",
            captured_at_utc="2020-04-15T10:00:00Z",
        )

        with db.read_conn() as conn:
            # 1. The reported user bug: "evie's birthday" MUST match "2025/Evie's 11th birthday"
            for variant_query in (
                "evie's birthday",
                "evie\u2019s birthday",  # curly apostrophe
                "evies birthday",
                "evie birthday",
                "birthday evie",
            ):
                res = folders_q.search_folders(conn, variant_query, embedder=_null_embedder)
                assert res.used_semantic is False
                assert len(res.items) >= 1, f"Expected match for {variant_query!r}"
                top = res.items[0]
                assert top.folder_path == "2025/Evie's 11th birthday"
                assert top.leaf_name == "Evie's 11th birthday"
                assert top.library_id == lib_photos
                assert top.library_name == "Family Photos"
                assert top.asset_count == 2
                assert top.cover_asset_id == evie_cover
                assert top.cover_url == f"/media/proxy/{evie_cover}/micro_320"
                assert top.match_reason == "tokens"
                assert top.score >= 0.80

            # 2. Exact phrase ranks strictly above multi-token non-contiguous match
            _insert_asset(
                db,
                lib_photos,
                rel_path="2026/Evie's Birthday/exact.jpg",
                captured_at_utc="2026-05-12T10:00:00Z",
            )
            ranked = folders_q.search_folders(conn, "evie's birthday", embedder=_null_embedder)
            assert [h.folder_path for h in ranked.items[:2]] == [
                "2026/Evie's Birthday",
                "2025/Evie's 11th birthday",
            ]
            assert ranked.items[0].match_reason == "exact"
            assert ranked.items[1].match_reason == "tokens"
            assert ranked.items[0].score > ranked.items[1].score

            # 3. Typo tolerance ("evie brithday" transposition & "evee birtday")
            typo_res = folders_q.search_folders(conn, "evie brithday", embedder=_null_embedder)
            assert len(typo_res.items) >= 1
            assert typo_res.items[0].match_reason == "fuzzy"
            assert "Evie's" in typo_res.items[0].leaf_name

            # 4. Partial phrasing ("evie's birthday party") still finds Evie's birthday folders
            party_res = folders_q.search_folders(
                conn,
                "evie's birthday party",
                embedder=_null_embedder,
            )
            assert len(party_res.items) >= 1
            assert "birthday" in party_res.items[0].leaf_name.lower()

            # 5. CamelCase + hyphen + underscore splitting ("summer trip italy")
            camel_res = folders_q.search_folders(
                conn,
                "summer trip italy",
                embedder=_null_embedder,
            )
            assert camel_res.items[0].folder_path == "2024/SummerTrip-Italy_2024"
            assert camel_res.items[0].match_reason == "exact"

            # 6. Diacritic normalization ("cafe paris" -> "2024/Café Paris") & Unicode non-Latin
            cafe_res = folders_q.search_folders(conn, "cafe paris", embedder=_null_embedder)
            assert cafe_res.items[0].folder_path == "2024/Café Paris"
            assert cafe_res.items[0].match_reason == "exact"

            _insert_asset(
                db,
                lib_photos,
                rel_path="2024/東京 旅行/shibuya.jpg",
                captured_at_utc="2024-09-01T09:00:00Z",
            )
            cjk_res = folders_q.search_folders(conn, "東京", embedder=_null_embedder)
            assert cjk_res.items[0].folder_path == "2024/東京 旅行"
            assert cjk_res.items[0].match_reason == "exact"

            # 7. Library filter & limit
            lib_only = folders_q.search_folders(
                conn,
                "tax",
                library_id=lib_photos,
                embedder=_null_embedder,
            )
            assert lib_only.items == []
            arch_only = folders_q.search_folders(
                conn,
                "tax",
                library_id=lib_archive,
                embedder=_null_embedder,
            )
            assert [h.folder_path for h in arch_only.items] == ["2020/Tax Receipts"]
    finally:
        db.close()


def test_folder_search_semantic_mock_embedder_rrf_and_caching(tmp_path: Path) -> None:
    _, db = _setup_env(tmp_path)
    try:
        lib_id = _insert_library(db, "Photos", tmp_path / "photos")
        _insert_asset(db, lib_id, rel_path="2025/Evie's 11th birthday/a.jpg")
        _insert_asset(db, lib_id, rel_path="2024/Maui Coast/b.jpg")
        _insert_asset(db, lib_id, rel_path="2023/Christmas Morning/c.jpg")
        _insert_asset(db, lib_id, rel_path="2024/Tax Receipts/d.jpg")

        spy = _SpySemanticEmbedder()

        with db.read_conn() as conn:
            # 1. Pure semantic match with zero lexical overlap: "ocean vacation" -> "2024/Maui Coast"
            sem_res = folders_q.search_folders(conn, "ocean vacation", embedder=spy)
            assert sem_res.used_semantic is True
            assert len(sem_res.items) == 1
            assert sem_res.items[0].folder_path == "2024/Maui Coast"
            assert sem_res.items[0].match_reason == "semantic"
            first_call_count = len(spy.calls)
            # 6 unique folders ("2025", "2025/Evie's 11th birthday", "2024", "2024/Maui Coast",
            # "2023", "2023/Christmas Morning", "2024/Tax Receipts" -> 7 unique folders) + 1 query
            assert first_call_count == 8

            # 2. Second query reuses cached folder embeddings -> ONLY 1 new embed call (the query)!
            sem_res2 = folders_q.search_folders(conn, "xmas", embedder=spy)
            assert sem_res2.used_semantic is True
            assert sem_res2.items[0].folder_path == "2023/Christmas Morning"
            assert sem_res2.items[0].match_reason == "semantic"
            assert len(spy.calls) == first_call_count + 1

            # 3. Hybrid RRF: "evie bday" gets Layer 1 ("evie") + Layer 2 ("evie"+"birthday") consensus
            bday_res = folders_q.search_folders(conn, "evie bday", embedder=spy)
            assert bday_res.used_semantic is True
            assert bday_res.items[0].folder_path == "2025/Evie's 11th birthday"
            assert len(spy.calls) == first_call_count + 2

            # 4. Graceful fallback when embedder raises an exception (offline / unavailable)
            def _broken_embedder(_text: str) -> Any:
                raise RuntimeError("offline: weights unavailable")

            fallback_res = folders_q.search_folders(
                conn,
                "evie's birthday",
                embedder=_broken_embedder,
            )
            assert fallback_res.used_semantic is False
            assert fallback_res.items[0].folder_path == "2025/Evie's 11th birthday"
            assert fallback_res.items[0].match_reason == "tokens"
    finally:
        db.close()


def test_folder_search_http_routes_and_upgraded_root_endpoint(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_id = _insert_library(db, "Photos", tmp_path / "photos")
        cover_id = _insert_asset(
            db,
            lib_id,
            rel_path="2025/Evie's 11th birthday/IMG_100.jpg",
            captured_at_utc="2025-05-12T18:00:00Z",
        )
        _insert_asset(
            db,
            lib_id,
            rel_path="2024/Maui Coast/beach.jpg",
            captured_at_utc="2024-08-10T18:00:00Z",
        )

        spy = _SpySemanticEmbedder()
        app = create_app(
            config=cfg,
            db=db,
            theme_dir=tmp_path / "no-theme",
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
            query_embedder=spy,
        )
        with TestClient(app) as client:
            # GET /api/folders/search?q=evie's birthday
            r_search = client.get(
                "/api/folders/search",
                params={"q": "evie's birthday", "library_id": lib_id, "limit": 50},
            )
            assert r_search.status_code == 200
            body = r_search.json()
            assert body["used_semantic"] is True
            assert body["items"][0]["folder_path"] == "2025/Evie's 11th birthday"
            assert body["items"][0]["cover_asset_id"] == cover_id
            assert body["items"][0]["cover_url"] == f"/media/proxy/{cover_id}/micro_320"
            assert body["items"][0]["match_reason"] == "tokens"

            # Semantic match through HTTP route
            r_sem = client.get("/api/folders/search", params={"q": "beach getaway"})
            assert r_sem.status_code == 200
            assert r_sem.json()["items"][0]["folder_path"] == "2024/Maui Coast"
            assert r_sem.json()["items"][0]["match_reason"] == "semantic"

            # Upgraded GET /api/folders?q=...
            r_root_q = client.get("/api/folders", params={"q": "evie's birthday"})
            assert r_root_q.status_code == 200
            assert r_root_q.json()["items"][0]["folder_path"] == "2025/Evie's 11th birthday"

            # GET /api/folders without q returns flat folder list
            r_root_all = client.get("/api/folders", params={"limit": 50})
            assert r_root_all.status_code == 200
            all_paths = {item["folder_path"] for item in r_root_all.json()["items"]}
            assert "2025/Evie's 11th birthday" in all_paths
            assert "2024/Maui Coast" in all_paths
    finally:
        db.close()


# ---------------------------------------------------------------------------
# PART 2: Atomic Catalog-Preserving Move Photos Between Folders Tests
# ---------------------------------------------------------------------------


def test_atomic_move_same_library_preserves_all_catalog_metadata_fts_events_and_undo(
    tmp_path: Path,
) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_root = tmp_path / "lib_main"
        lib_id = _insert_library(db, "Photos", lib_root)
        raw_bytes = b"JPEG_BINARY_CONTENT_EVIE_CANDLES_12345"
        asset_id = _insert_asset(
            db,
            lib_id,
            rel_path="2025/Unsorted/IMG_001.jpg",
            root_path=lib_root,
            content=raw_bytes,
            rating=5,
            flag="pick",
            color_label="purple",
            is_favorite=1,
            user_caption="Evie blowing out birthday candles",
        )

        # Attach faces, face_embeddings, edit_stack, ai_denoise_cache, collection, share link, proxy
        with db.write_tx() as conn:
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('onnx_local', 'buffalo_l', 'face_embed')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            person_id = int(
                conn.execute(
                    "INSERT INTO people (display_name, sort_name) VALUES ('Evie', 'evie') RETURNING id"
                ).fetchone()["id"]
            )
            emb_blob = struct.pack("<512f", *([0.1] * 512))
            face_id = int(
                conn.execute(
                    """
                    INSERT INTO face_detections (
                        asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                        landmarks_5pt_json, det_score, quality_score, embedding_f32,
                        person_id, assignment_state
                    )
                    VALUES (?, ?, 0.2, 0.2, 0.3, 0.3, '[]', 0.99, 0.95, ?, ?, 'user_confirmed')
                    RETURNING id
                    """,
                    (asset_id, mc_id, emb_blob, person_id),
                ).fetchone()["id"]
            )
            conn.execute(
                "INSERT INTO face_embeddings (face_id, embedding_f32) VALUES (?, ?)",
                (face_id, emb_blob),
            )
            edit_stack_id = int(
                conn.execute(
                    """
                    INSERT INTO asset_edit_stacks (asset_id, version, is_active, recipe_json)
                    VALUES (?, 1, 1, '{"exposure": 0.45, "vibrance": 12}')
                    RETURNING id
                    """,
                    (asset_id,),
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO ai_denoise_cache (asset_id, model_id, rel_path, width, height)
                VALUES (?, 'builtin_bm3d', 'denoise/1.f16', 4000, 3000)
                """,
                (asset_id,),
            )
            coll_id = int(
                conn.execute(
                    """
                    INSERT INTO collections (slug, title, collection_type)
                    VALUES ('evie-favorites', 'Evie Favorites', 'manual')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                "INSERT INTO collection_assets (collection_id, asset_id) VALUES (?, ?)",
                (coll_id, asset_id),
            )
            share_id = int(
                conn.execute(
                    """
                    INSERT INTO shared_links (token, title, created_at)
                    VALUES ('tok_evie_11', 'Evie 11th', '2025-05-12T18:00:00Z')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                "INSERT INTO shared_link_assets (link_id, asset_id, position) VALUES (?, ?, 0)",
                (share_id, asset_id),
            )
            conn.execute(
                """
                INSERT INTO share_guest_notes (share_link_id, asset_id, guest_name, note_text)
                VALUES (?, ?, 'Grandma', 'So cute!')
                """,
                (share_id, asset_id),
            )
            conn.execute(
                """
                INSERT INTO asset_proxies (
                    asset_id, tier, rel_path, format, width, height, byte_size, source_mtime_ns
                )
                VALUES (?, 'micro_320', 'proxies/1_320.webp', 'webp', 320, 240, 8192, 1)
                """,
                (asset_id,),
            )

        hub = _RecordingEventHub()
        result = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[asset_id],
            target_library_id=lib_id,
            target_folder_path="2025/Evie's 11th birthday",
            create_folder=True,
            move_companions=True,
            event_hub=hub,
        )

        assert result["moved_count"] == 1
        assert result["skipped_count"] == 0
        assert result["failed_count"] == 0
        assert result["errors"] == []

        moved_entry = result["moved"][0]
        assert moved_entry["asset_id"] == asset_id
        assert moved_entry["old_library_id"] == lib_id
        assert moved_entry["old_dir_path"] == "2025/Unsorted"
        assert moved_entry["new_library_id"] == lib_id
        assert moved_entry["new_dir_path"] == "2025/Evie's 11th birthday"
        assert moved_entry["new_rel_path"] == "2025/Evie's 11th birthday/IMG_001.jpg"
        assert moved_entry["used_cross_fs_copy"] is False

        # Undo metadata captures exact prior (asset_id, old_library_id, old_dir_path)
        assert result["undo"] == [
            {
                "asset_id": asset_id,
                "old_library_id": lib_id,
                "old_dir_path": "2025/Unsorted",
                "old_rel_path": "2025/Unsorted/IMG_001.jpg",
                "old_filename": "IMG_001.jpg",
            }
        ]

        # Filesystem verified
        old_disk = lib_root / "2025/Unsorted/IMG_001.jpg"
        new_disk = lib_root / "2025/Evie's 11th birthday/IMG_001.jpg"
        assert not old_disk.exists()
        assert new_disk.is_file()
        assert new_disk.read_bytes() == raw_bytes
        new_stat = new_disk.stat()

        # Verify 100% catalog preservation + updated filesystem columns + FTS5 + event_journal
        with db.read_conn() as conn:
            row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
            assert row is not None
            assert int(row["id"]) == asset_id
            assert int(row["library_id"]) == lib_id
            assert row["rel_path"] == "2025/Evie's 11th birthday/IMG_001.jpg"
            assert row["dir_path"] == "2025/Evie's 11th birthday"
            assert row["filename"] == "IMG_001.jpg"
            assert row["stem"] == "IMG_001"
            assert int(row["mtime_ns"]) == int(new_stat.st_mtime_ns)
            assert int(row["inode"]) == int(new_stat.st_ino)
            assert int(row["dev_id"]) == int(new_stat.st_dev)
            assert int(row["rating"]) == 5
            assert row["flag"] == "pick"
            assert row["color_label"] == "purple"
            assert int(row["is_favorite"]) == 1
            assert row["user_caption"] == "Evie blowing out birthday candles"

            # Faces, edit_stacks, ai_denoise_cache, collections, share links, proxies intact
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM face_detections WHERE id = ? AND asset_id = ?",
                    (face_id, asset_id),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM face_embeddings WHERE face_id = ?",
                    (face_id,),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT recipe_json FROM asset_edit_stacks WHERE id = ? AND asset_id = ?",
                    (edit_stack_id, asset_id),
                ).fetchone()["recipe_json"]
                == '{"exposure": 0.45, "vibrance": 12}'
            )
            assert (
                conn.execute(
                    "SELECT rel_path FROM ai_denoise_cache WHERE asset_id = ?",
                    (asset_id,),
                ).fetchone()["rel_path"]
                == "denoise/1.f16"
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM collection_assets WHERE collection_id = ? AND asset_id = ?",
                    (coll_id, asset_id),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM shared_link_assets WHERE link_id = ? AND asset_id = ?",
                    (share_id, asset_id),
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT note_text FROM share_guest_notes WHERE share_link_id = ? AND asset_id = ?",
                    (share_id, asset_id),
                ).fetchone()["note_text"]
                == "So cute!"
            )
            proxy_mtime = conn.execute(
                "SELECT source_mtime_ns FROM asset_proxies WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()["source_mtime_ns"]
            assert int(proxy_mtime) == int(new_stat.st_mtime_ns)

            # FTS5 synced with new path
            fts_hit = conn.execute(
                "SELECT rowid FROM fts_assets WHERE fts_assets MATCH '\"11th\" AND \"birthday\"'"
            ).fetchall()
            assert [int(r["rowid"]) for r in fts_hit] == [asset_id]

            # event_journal recorded asset_updated
            journal_rows = conn.execute(
                "SELECT event_name, payload_json FROM event_journal ORDER BY seq ASC"
            ).fetchall()
            assert len(journal_rows) == 1
            assert journal_rows[0]["event_name"] == "asset_updated"
            j_payload = json.loads(journal_rows[0]["payload_json"])
            assert j_payload["asset_id"] == asset_id
            assert j_payload["dir_path"] == "2025/Evie's 11th birthday"

            # Folder tree cache refreshed automatically
            tree = folders_q.get_folder_tree(conn)
            child_paths = [c.path for c in tree.libraries[0].children[0].children]
            assert "2025/Evie's 11th birthday" in child_paths
            assert "2025/Unsorted" not in child_paths

        # EventHub received live notification
        assert len(hub.events) == 1
        assert hub.events[0][0] == "asset_updated"
        assert hub.events[0][1]["id"] == asset_id

        # 1-click Undo moves asset cleanly back to prior (old_library_id, old_dir_path)
        undo_item = result["undo"][0]
        undo_res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[undo_item["asset_id"]],
            target_library_id=undo_item["old_library_id"],
            target_folder_path=undo_item["old_dir_path"],
            create_folder=True,
        )
        assert undo_res["moved_count"] == 1
        assert old_disk.is_file()
        assert old_disk.read_bytes() == raw_bytes
        assert not new_disk.exists()
    finally:
        db.close()


def test_atomic_move_cross_library_and_cross_filesystem_exdev_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_a_root = tmp_path / "lib_a"
        lib_b_root = tmp_path / "lib_b"
        lib_a = _insert_library(db, "Inbox Drive", lib_a_root)
        lib_b = _insert_library(db, "NAS Archive", lib_b_root)

        payload_bytes = b"CROSS_FS_IMAGE_PAYLOAD_" * 512
        aid = _insert_asset(
            db,
            lib_a,
            rel_path="Drop/DSC_0042.jpg",
            root_path=lib_a_root,
            content=payload_bytes,
            rating=4,
            user_caption="Cross-FS shot",
        )
        # Seed a sqlite-vec text embedding to verify library_id updates in-place with zero re-embed
        vec_blob = np.full(384, 1.0 / np.sqrt(384.0), dtype=np.float32).tobytes()
        with db.write_tx() as conn:
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type, embedding_dim)
                    VALUES ('onnx_local', 'BAAI/bge-small-en-v1.5', 'text_embed', 384)
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO vec_text_embeddings (
                    asset_id, embedding, library_id, captured_year, media_type, model_config_id
                )
                VALUES (?, ?, ?, 2025, 'photo', ?)
                """,
                (aid, vec_blob, lib_a, mc_id),
            )

        # Simulate EXDEV on cross-device os.replace(src, dst) while allowing atomic os.replace(tmp, dst)
        real_replace = os.replace
        exdev_triggered = False

        def _fake_replace(src: Any, dst: Any) -> None:
            nonlocal exdev_triggered
            src_name = Path(src).name
            if not src_name.startswith(".mirrormere_move_"):
                exdev_triggered = True
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            real_replace(src, dst)

        monkeypatch.setattr(folder_mover.os, "replace", _fake_replace)

        res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[aid],
            target_library_id=lib_b,
            target_folder_path="2025/Trips/Kyoto",
            create_folder=True,
        )

        assert exdev_triggered is True
        assert res["moved_count"] == 1
        assert res["failed_count"] == 0
        assert res["moved"][0]["used_cross_fs_copy"] is True
        assert res["moved"][0]["old_library_id"] == lib_a
        assert res["moved"][0]["new_library_id"] == lib_b
        assert res["moved"][0]["new_rel_path"] == "2025/Trips/Kyoto/DSC_0042.jpg"

        dest_file = lib_b_root / "2025/Trips/Kyoto/DSC_0042.jpg"
        assert dest_file.is_file()
        assert dest_file.read_bytes() == payload_bytes
        assert not (lib_a_root / "Drop/DSC_0042.jpg").exists()
        # No stray .tmp files left behind
        assert list(dest_file.parent.glob("*.tmp")) == []

        with db.read_conn() as conn:
            row = conn.execute("SELECT * FROM assets WHERE id = ?", (aid,)).fetchone()
            assert int(row["library_id"]) == lib_b
            assert row["dir_path"] == "2025/Trips/Kyoto"
            assert int(row["rating"]) == 4
            assert row["user_caption"] == "Cross-FS shot"
            vec_row = conn.execute(
                "SELECT library_id FROM vec_text_embeddings WHERE asset_id = ?",
                (aid,),
            ).fetchone()
            assert vec_row is not None
            assert int(vec_row["library_id"]) == lib_b
    finally:
        db.close()


def test_atomic_move_companions_raw_jpeg_live_photo_and_sidecars(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, "Photos", lib_root)

        # 1. RAW + JPEG pair with DB-tracked .xmp + on-disk .dop & .aae sidecars
        raw_id = _insert_asset(
            db,
            lib_id,
            rel_path="Shoot/IMG_100.ARW",
            root_path=lib_root,
            content=b"RAW_BYTES_100",
            is_raw=1,
            mime_type="image/x-sony-arw",
            rating=5,
        )
        jpg_id = _insert_asset(
            db,
            lib_id,
            rel_path="Shoot/IMG_100.JPG",
            root_path=lib_root,
            content=b"JPG_BYTES_100",
        )
        # Unrelated exact_duplicate should NOT be pulled in as a companion
        dup_id = _insert_asset(
            db,
            lib_id,
            rel_path="Other/IMG_100_copy.JPG",
            root_path=lib_root,
            content=b"JPG_BYTES_100",
        )

        xmp_path = lib_root / "Shoot/IMG_100.xmp"
        xmp_path.write_text("<x:xmpmeta>adobe</x:xmpmeta>", encoding="utf-8")
        dop_path = lib_root / "Shoot/IMG_100.ARW.dop"
        dop_path.write_text("dxo-settings", encoding="utf-8")
        aae_path = lib_root / "Shoot/IMG_100.JPG.aae"
        aae_path.write_text("<plist>apple</plist>", encoding="utf-8")

        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, status)
                VALUES (?, ?, 'raw_jpeg', 'active')
                """,
                (raw_id, jpg_id),
            )
            conn.execute(
                """
                INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, status)
                VALUES (?, ?, 'exact_duplicate', 'active')
                """,
                (jpg_id, dup_id),
            )
            xmp_st = xmp_path.stat()
            conn.execute(
                """
                INSERT INTO asset_external_sidecars (
                    asset_id, library_id, rel_path, sidecar_type, file_size, mtime_ns
                )
                VALUES (?, ?, 'Shoot/IMG_100.xmp', 'xmp_adobe', ?, ?)
                """,
                (raw_id, lib_id, int(xmp_st.st_size), int(xmp_st.st_mtime_ns)),
            )

        res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[raw_id],
            target_library_id=lib_id,
            target_folder_path="Curated/Selects",
            create_folder=True,
            move_companions=True,
        )

        assert res["moved_count"] == 2
        assert res["failed_count"] == 0
        moved_by_id = {m["asset_id"]: m for m in res["moved"]}
        assert set(moved_by_id.keys()) == {raw_id, jpg_id}
        assert moved_by_id[raw_id]["is_companion"] is False
        assert moved_by_id[jpg_id]["is_companion"] is True
        assert moved_by_id[jpg_id]["companion_of_asset_id"] == raw_id

        # RAW, JPEG, .xmp, .dop, .aae ALL moved; exact_duplicate stayed put!
        assert (lib_root / "Curated/Selects/IMG_100.ARW").read_bytes() == b"RAW_BYTES_100"
        assert (lib_root / "Curated/Selects/IMG_100.JPG").read_bytes() == b"JPG_BYTES_100"
        assert (lib_root / "Curated/Selects/IMG_100.xmp").read_text(encoding="utf-8") == "<x:xmpmeta>adobe</x:xmpmeta>"
        assert (lib_root / "Curated/Selects/IMG_100.ARW.dop").read_text(encoding="utf-8") == "dxo-settings"
        assert (lib_root / "Curated/Selects/IMG_100.JPG.aae").read_text(encoding="utf-8") == "<plist>apple</plist>"
        assert not xmp_path.exists()
        assert not dop_path.exists()
        assert not aae_path.exists()
        assert (lib_root / "Other/IMG_100_copy.JPG").is_file()

        with db.read_conn() as conn:
            sc_rows = conn.execute(
                "SELECT asset_id, rel_path, sidecar_type FROM asset_external_sidecars ORDER BY rel_path"
            ).fetchall()
            sc_rels = {str(r["rel_path"]): (int(r["asset_id"]), str(r["sidecar_type"])) for r in sc_rows}
            assert sc_rels == {
                "Curated/Selects/IMG_100.ARW.dop": (raw_id, "dxo_dop"),
                "Curated/Selects/IMG_100.JPG.aae": (jpg_id, "apple_aae"),
                "Curated/Selects/IMG_100.xmp": (raw_id, "xmp_adobe"),
            }

        # 2. Live Photo pair (HEIC + MOV via primary_asset_id)
        heic_id = _insert_asset(
            db,
            lib_id,
            rel_path="Phone/IMG_200.HEIC",
            root_path=lib_root,
            content=b"HEIC_STILL",
            mime_type="image/heic",
        )
        mov_id = _insert_asset(
            db,
            lib_id,
            rel_path="Phone/IMG_200.MOV",
            root_path=lib_root,
            content=b"MOV_MOTION",
            media_type="live_photo_motion",
            mime_type="video/quicktime",
            primary_asset_id=heic_id,
        )
        lp_res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[heic_id],
            target_library_id=lib_id,
            target_folder_path="Curated/Live",
            create_folder=True,
            move_companions=True,
        )
        assert lp_res["moved_count"] == 2
        assert (lib_root / "Curated/Live/IMG_200.HEIC").read_bytes() == b"HEIC_STILL"
        assert (lib_root / "Curated/Live/IMG_200.MOV").read_bytes() == b"MOV_MOTION"

        # 3. move_companions=False leaves companion & sidecar untouched
        solo_raw = _insert_asset(
            db,
            lib_id,
            rel_path="Solo/IMG_300.ARW",
            root_path=lib_root,
            content=b"SOLO_RAW",
            is_raw=1,
        )
        solo_jpg = _insert_asset(
            db,
            lib_id,
            rel_path="Solo/IMG_300.JPG",
            root_path=lib_root,
            content=b"SOLO_JPG",
        )
        solo_xmp = lib_root / "Solo/IMG_300.xmp"
        solo_xmp.write_text("<xmp/>", encoding="utf-8")
        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, status)
                VALUES (?, ?, 'raw_jpeg', 'active')
                """,
                (solo_raw, solo_jpg),
            )
        solo_res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[solo_raw],
            target_library_id=lib_id,
            target_folder_path="Curated/SoloOnly",
            create_folder=True,
            move_companions=False,
        )
        assert solo_res["moved_count"] == 1
        assert (lib_root / "Curated/SoloOnly/IMG_300.ARW").is_file()
        assert (lib_root / "Solo/IMG_300.JPG").is_file()
        assert solo_xmp.is_file()
        assert mov_id != heic_id
    finally:
        db.close()


def test_atomic_move_collision_disambiguation_and_skip_same_folder(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, "Photos", lib_root)

        existing_id = _insert_asset(
            db,
            lib_id,
            rel_path="Target/IMG_001.jpg",
            root_path=lib_root,
            content=b"EXISTING_DEST_DO_NOT_OVERWRITE",
        )
        src1_id = _insert_asset(
            db,
            lib_id,
            rel_path="SrcA/IMG_001.jpg",
            root_path=lib_root,
            content=b"MOVED_FROM_A",
        )
        src2_id = _insert_asset(
            db,
            lib_id,
            rel_path="SrcB/IMG_001.jpg",
            root_path=lib_root,
            content=b"MOVED_FROM_B",
        )

        res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[existing_id, src1_id, src2_id],
            target_library_id=lib_id,
            target_folder_path="Target",
            create_folder=False,
        )

        # existing_id is skipped (already in Target); src1 -> IMG_001_1.jpg; src2 -> IMG_001_2.jpg
        assert res["skipped_count"] == 1
        assert res["moved_count"] == 2
        assert res["failed_count"] == 0
        assert [m["new_filename"] for m in res["moved"]] == ["IMG_001_1.jpg", "IMG_001_2.jpg"]

        assert (lib_root / "Target/IMG_001.jpg").read_bytes() == b"EXISTING_DEST_DO_NOT_OVERWRITE"
        assert (lib_root / "Target/IMG_001_1.jpg").read_bytes() == b"MOVED_FROM_A"
        assert (lib_root / "Target/IMG_001_2.jpg").read_bytes() == b"MOVED_FROM_B"

        # RAW+JPEG pair + sidecar collision keeps matching disambiguated stems
        (lib_root / "Target/PAIR_01.JPG").write_bytes(b"PREEXISTING_PAIR_JPG")
        pair_raw = _insert_asset(
            db,
            lib_id,
            rel_path="SrcPair/PAIR_01.ARW",
            root_path=lib_root,
            content=b"NEW_PAIR_RAW",
            is_raw=1,
        )
        pair_jpg = _insert_asset(
            db,
            lib_id,
            rel_path="SrcPair/PAIR_01.JPG",
            root_path=lib_root,
            content=b"NEW_PAIR_JPG",
        )
        (lib_root / "SrcPair/PAIR_01.xmp").write_text("<xmp>pair</xmp>", encoding="utf-8")
        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, status)
                VALUES (?, ?, 'raw_jpeg', 'active')
                """,
                (pair_raw, pair_jpg),
            )

        pair_res = folder_mover.move_assets_to_folder(
            db,
            cfg,
            asset_ids=[pair_raw],
            target_library_id=lib_id,
            target_folder_path="Target",
            create_folder=False,
            move_companions=True,
        )
        assert pair_res["moved_count"] == 2
        assert {m["new_filename"] for m in pair_res["moved"]} == {"PAIR_01_1.ARW", "PAIR_01_1.JPG"}
        assert (lib_root / "Target/PAIR_01.JPG").read_bytes() == b"PREEXISTING_PAIR_JPG"
        assert (lib_root / "Target/PAIR_01_1.ARW").read_bytes() == b"NEW_PAIR_RAW"
        assert (lib_root / "Target/PAIR_01_1.JPG").read_bytes() == b"NEW_PAIR_JPG"
        assert (lib_root / "Target/PAIR_01_1.xmp").read_text(encoding="utf-8") == "<xmp>pair</xmp>"
    finally:
        db.close()


def test_move_assets_api_path_traversal_rejection_and_readonly_guard(tmp_path: Path) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        outside_dir = tmp_path / "outside_secret"
        outside_dir.mkdir(parents=True, exist_ok=True)
        lib_id = _insert_library(db, "Photos", lib_root)
        aid = _insert_asset(
            db,
            lib_id,
            rel_path="Inbox/IMG_999.jpg",
            root_path=lib_root,
            content=b"SAFE_PHOTO",
        )
        # Symlink inside library pointing outside library root
        escape_link = lib_root / "escape_link"
        escape_link.symlink_to(outside_dir)

        csrf = "test-csrf-token-folders-move"
        app = create_app(
            config=cfg,
            db=db,
            csrf_token=csrf,
            theme_dir=tmp_path / "no-theme",
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
        )
        headers = {CSRF_HEADER: csrf}

        with TestClient(app) as client:
            # 1. Path traversal, absolute path, drive path, null byte, symlink escape -> 400
            for bad_path in (
                "../outside_secret",
                "sub/../../outside_secret",
                "/etc/passwd",
                "\\windows\\system32",
                "C:\\secret",
                "2025/\x00bad",
                "escape_link",
                "escape_link/nested",
            ):
                resp = client.post(
                    "/api/folders/move-assets",
                    headers=headers,
                    json={
                        "asset_ids": [aid],
                        "target_library_id": lib_id,
                        "target_folder_path": bad_path,
                        "create_folder": True,
                    },
                )
                assert resp.status_code == 400, f"Expected 400 for bad_path={bad_path!r}, got {resp.status_code}"

            # 2. Non-existent folder with create_folder=False -> 400
            missing_dir_resp = client.post(
                "/api/folders/move-assets",
                headers=headers,
                json={
                    "asset_ids": [aid],
                    "target_library_id": lib_id,
                    "target_folder_path": "2025/DoesNotExistYet",
                    "create_folder": False,
                },
            )
            assert missing_dir_resp.status_code == 400

            # 3. Unknown target_library_id -> 404
            missing_lib_resp = client.post(
                "/api/folders/move-assets",
                headers=headers,
                json={
                    "asset_ids": [aid],
                    "target_library_id": 99999,
                    "target_folder_path": "2025/Ok",
                    "create_folder": True,
                },
            )
            assert missing_lib_resp.status_code == 404

            # 4. Partial batch resilience: [aid, 999999] moves aid and records error for 999999
            ok_resp = client.post(
                "/api/folders/move-assets",
                headers=headers,
                json={
                    "asset_ids": [aid, 999999],
                    "target_library_id": lib_id,
                    "target_folder_path": "2025/Organized",
                    "create_folder": True,
                },
            )
            assert ok_resp.status_code == 200
            body = ok_resp.json()
            assert body["moved_count"] == 1
            assert body["failed_count"] == 1
            assert body["moved"][0]["new_rel_path"] == "2025/Organized/IMG_999.jpg"
            assert body["errors"][0]["asset_id"] == 999999
            assert (lib_root / "2025/Organized/IMG_999.jpg").read_bytes() == b"SAFE_PHOTO"

        # 5. Read-only mode guard returns 503 (both full app middleware & direct router mount)
        ro_app = create_app(
            config=cfg,
            db=db,
            csrf_token=csrf,
            read_only_mode=True,
            theme_dir=tmp_path / "no-theme",
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
        )
        with TestClient(ro_app) as ro_client:
            ro_resp = ro_client.post(
                "/api/folders/move-assets",
                headers=headers,
                json={
                    "asset_ids": [aid],
                    "target_library_id": lib_id,
                    "target_folder_path": "2025/Blocked",
                    "create_folder": True,
                },
            )
            assert ro_resp.status_code == 503

        bare_ro_app = FastAPI()
        bare_ro_app.state.db = db
        bare_ro_app.state.read_only_mode = True
        bare_ro_app.include_router(folders_route.router)
        with TestClient(bare_ro_app) as bare_client:
            bare_resp = bare_client.post(
                "/api/folders/move-assets",
                json={
                    "asset_ids": [aid],
                    "target_library_id": lib_id,
                    "target_folder_path": "2025/Blocked",
                    "create_folder": True,
                },
            )
            assert bare_resp.status_code == 503
    finally:
        db.close()


def test_atomic_move_rolls_back_disk_if_db_commit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, db = _setup_env(tmp_path)
    try:
        lib_root = tmp_path / "photos"
        lib_id = _insert_library(db, "Photos", lib_root)
        aid = _insert_asset(
            db,
            lib_id,
            rel_path="Original/IMG_555.jpg",
            root_path=lib_root,
            content=b"MUST_SURVIVE_ROLLBACK",
        )

        # Force sync_asset_search_doc inside the write_tx to fail -> triggers rollback!
        def _boom(_conn: Any, _asset_id: int) -> bool:
            raise RuntimeError("simulated DB failure")

        monkeypatch.setattr(folder_mover.assets_q, "sync_asset_search_doc", _boom)

        for force_cross in (False, True):
            res = folder_mover.move_assets_to_folder(
                db,
                cfg,
                asset_ids=[aid],
                target_library_id=lib_id,
                target_folder_path="DestRollback",
                create_folder=True,
                _force_cross_fs=force_cross,
            )
            assert res["moved_count"] == 0
            assert res["failed_count"] == 1
            assert "simulated DB failure" in res["errors"][0]["error"]
            # Source file is STILL intact on disk and destination does NOT exist!
            assert (lib_root / "Original/IMG_555.jpg").read_bytes() == b"MUST_SURVIVE_ROLLBACK"
            assert not (lib_root / "DestRollback/IMG_555.jpg").exists()
    finally:
        db.close()


def test_folder_search_real_bge_small_zero_vram_smoke(tmp_path: Path) -> None:
    """Verify real CPU bge-small semantic folder search when cached locally (0 MiB VRAM)."""
    _, db = _setup_env(tmp_path)
    try:
        lib_id = _insert_library(db, "Photos", tmp_path / "photos")
        _insert_asset(db, lib_id, rel_path="2025/Evie's 11th birthday/a.jpg")
        _insert_asset(db, lib_id, rel_path="2024/Maui Beach Trip/b.jpg")
        _insert_asset(db, lib_id, rel_path="2023/Christmas Morning/c.jpg")
        _insert_asset(db, lib_id, rel_path="2024/Tax Receipts/d.jpg")

        with db.read_conn() as conn:
            res_evie = folders_q.search_folders(conn, "evie's birthday")
            assert res_evie.items[0].folder_path == "2025/Evie's 11th birthday"

            if res_evie.used_semantic:
                res_bday = folders_q.search_folders(conn, "evie bday")
                assert res_bday.items[0].folder_path == "2025/Evie's 11th birthday"

                res_xmas = folders_q.search_folders(conn, "xmas")
                assert res_xmas.items[0].folder_path == "2023/Christmas Morning"
                assert res_xmas.items[0].match_reason == "semantic"

                res_ocean = folders_q.search_folders(conn, "ocean vacation")
                assert res_ocean.items[0].folder_path == "2024/Maui Beach Trip"
                assert res_ocean.items[0].match_reason == "semantic"
    finally:
        db.close()
