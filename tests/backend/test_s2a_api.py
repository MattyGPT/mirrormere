"""Sprint 2A Wave 2 REST API tests: Similar Photos, 3-Way RRF Filters, Map/Routes, Settings & OCR."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import CollectionCreate


def _unit_vec(
    dim: int,
    primary_axis: int,
    secondary_axis: int | None = None,
    secondary_weight: float = 0.0,
) -> bytes:
    vec = np.zeros(dim, dtype=np.float32)
    vec[primary_axis % dim] = 1.0
    if secondary_axis is not None and secondary_weight != 0.0:
        vec[secondary_axis % dim] += float(secondary_weight)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec.tobytes()


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_app(
    tmp_path: Path,
    *,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
    ocr_engine: Any | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        query_embedder=query_embedder,
        visual_query_embedder=visual_query_embedder,
        ocr_engine=ocr_engine,
    )
    return app, cfg, db


def _insert_library(db: Database, root_path: Path, name: str = "Main") -> int:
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
    captured_at_utc: str = "2026-06-15T12:00:00.000Z",
    year: int = 2026,
    month: int = 6,
    day: int = 15,
    rating: int = 0,
    user_caption: str | None = None,
    media_type: str = "photo",
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, user_caption
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'image/jpeg', 120000, 1750000000000000000,
                    1600, 1200, 1.3333, ?, ?, ?, ?, ?, ?)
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
                captured_at_utc,
                year,
                month,
                day,
                rating,
                user_caption,
            ),
        ).fetchone()
        asset_id = int(row["id"])
        assets_q.sync_asset_search_doc(conn, asset_id)
    return asset_id


def test_similar_assets_endpoint_and_exclude_same_day(tmp_path: Path) -> None:
    """Verify GET /api/assets/{id}/similar with normal mode, exclude_same_day, library filter, and 404."""
    visual_q.clear_visual_vector_cache()
    app, _, db = _make_app(tmp_path)
    try:
        lib1 = _insert_library(db, tmp_path / "lib1", name="Lib1")
        lib2 = _insert_library(db, tmp_path / "lib2", name="Lib2")

        a_src = _insert_asset(
            db, lib1, rel_path="2025/src.jpg", captured_at_utc="2025-07-10T10:00:00Z", year=2025, month=7, day=10
        )
        a_same_day = _insert_asset(
            db, lib1, rel_path="2025/same_day.jpg", captured_at_utc="2025-07-10T10:03:00Z", year=2025, month=7, day=10
        )
        a_other_day = _insert_asset(
            db, lib1, rel_path="2024/other_day.jpg", captured_at_utc="2024-08-20T14:00:00Z", year=2024, month=8, day=20
        )
        a_lib2 = _insert_asset(
            db, lib2, rel_path="2024/other_lib.jpg", captured_at_utc="2024-08-21T14:00:00Z", year=2024, month=8, day=21
        )

        with db.write_tx() as conn:
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_src,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0),
                captured_year=2025,
                library_id=lib1,
                aesthetic_score=8.5,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_same_day,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=1, secondary_weight=0.1),
                captured_year=2025,
                library_id=lib1,
                aesthetic_score=8.2,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_other_day,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=2, secondary_weight=0.3),
                captured_year=2024,
                library_id=lib1,
                aesthetic_score=9.0,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_lib2,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 0, secondary_axis=3, secondary_weight=0.2),
                captured_year=2024,
                library_id=lib2,
                aesthetic_score=8.7,
            )

        with TestClient(app) as client:
            r404 = client.get("/api/assets/999999/similar")
            assert r404.status_code == 404

            r_all = client.get(f"/api/assets/{a_src}/similar?limit=10")
            assert r_all.status_code == 200
            body_all = r_all.json()
            assert body_all["source_asset_id"] == a_src
            assert [it["id"] for it in body_all["items"]] == [a_same_day, a_lib2, a_other_day]
            assert body_all["items"][0]["similarity"] > body_all["items"][1]["similarity"]
            assert body_all["query_ms"] >= 0.0

            r_diff = client.get(
                f"/api/assets/{a_src}/similar?limit=10&exclude_same_day=true&library_id={lib1}"
            )
            assert r_diff.status_code == 200
            body_diff = r_diff.json()
            assert [it["id"] for it in body_diff["items"]] == [a_other_day]
    finally:
        visual_q.clear_visual_vector_cache()
        db.close()


def test_three_way_rrf_search_and_sprint2a_filters_and_bbox_422(tmp_path: Path) -> None:
    """Verify 3-way RRF GET /api/search, GET /api/assets Sprint 2A filters, and 422 on malformed bbox."""
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()

    q_text = _unit_vec(384, 5)
    q_vis = _unit_vec(512, 11)
    app, _, db = _make_app(
        tmp_path,
        query_embedder=lambda _q: q_text,
        visual_query_embedder=lambda _q: q_vis,
    )
    try:
        lib_id = _insert_library(db, tmp_path / "photos")
        a_triple = _insert_asset(
            db, lib_id, rel_path="2026/triple.jpg", user_caption="Golden sunset over Seine", rating=5
        )
        a_blink = _insert_asset(
            db, lib_id, rel_path="2026/blink.jpg", user_caption="Golden sunset portrait", rating=4
        )
        a_clutter = _insert_asset(
            db, lib_id, rel_path="2026/clutter.jpg", user_caption="Golden sunset screenshot", rating=1
        )
        a_vis_only = _insert_asset(
            db, lib_id, rel_path="2026/vis_only.jpg", user_caption="Quiet afternoon", rating=3
        )

        with db.write_tx() as conn:
            search_q.upsert_text_embedding(
                conn,
                asset_id=a_triple,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(384, 5),
                doc_sha256="sha_triple",
                captured_year=2026,
                library_id=lib_id,
            )
            search_q.upsert_text_embedding(
                conn,
                asset_id=a_blink,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(384, 5, secondary_axis=6, secondary_weight=0.2),
                doc_sha256="sha_blink",
                captured_year=2026,
                library_id=lib_id,
            )

            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_triple,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=8.9,
                clutter_score=0.05,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_vis_only,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11, secondary_axis=12, secondary_weight=0.05),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=7.8,
                clutter_score=0.10,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_blink,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 11, secondary_axis=13, secondary_weight=0.3),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=8.4,
                clutter_score=0.08,
                is_clutter_candidate=False,
            )
            visual_q.upsert_image_embedding(
                conn,
                asset_id=a_clutter,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=_unit_vec(512, 40),
                captured_year=2026,
                library_id=lib_id,
                aesthetic_score=2.4,
                clutter_score=0.91,
                is_clutter_candidate=True,
            )

            faces_q.upsert_face_detection(
                conn,
                asset_id=a_triple,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.15,
                bbox_h=0.2,
                landmarks_5pt=[[0.25, 0.25]] * 5,
                det_score=0.98,
                quality_score=0.92,
                embedding_f32=_unit_vec(512, 1),
                ear_min=0.31,
                eye_sharpness=140.0,
                smile_score=0.82,
                is_blinking=False,
            )
            faces_q.upsert_face_detection(
                conn,
                asset_id=a_blink,
                bbox_x=0.3,
                bbox_y=0.2,
                bbox_w=0.15,
                bbox_h=0.2,
                landmarks_5pt=[[0.35, 0.25]] * 5,
                det_score=0.96,
                quality_score=0.88,
                embedding_f32=_unit_vec(512, 2),
                ear_min=0.13,
                eye_sharpness=38.0,
                smile_score=0.18,
                is_blinking=True,
            )

            map_ocr_q.upsert_asset_gps_rtree(conn, a_triple, 48.8566, 2.3522)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_blink, 48.8606, 2.3376)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_clutter, 35.6762, 139.6503)

        with TestClient(app) as client:
            # 1. Full 3-way RRF search
            r_rrf = client.get("/api/search", params={"q": "golden sunset", "mode": "hybrid"})
            assert r_rrf.status_code == 200
            data_rrf = r_rrf.json()
            assert data_rrf["mode"] == "hybrid"
            assert data_rrf["items"][0]["id"] == a_triple
            assert data_rrf["items"][0]["keyword_rank"] is not None
            assert data_rrf["items"][0]["semantic_rank"] == 1
            assert data_rrf["items"][0]["visual_rank"] == 1

            vis_hit = next(it for it in data_rrf["items"] if it["id"] == a_vis_only)
            assert vis_hit["keyword_rank"] is None
            assert vis_hit["visual_rank"] == 2

            # 2. Combined filters on GET /api/search
            r_filtered = client.get(
                "/api/search",
                params={
                    "q": "golden sunset",
                    "mode": "hybrid",
                    "min_aesthetic": 8.0,
                    "exclude_blinks": "true",
                    "exclude_clutter": "true",
                    "bbox": "48.0,49.5,1.5,3.0",
                },
            )
            assert r_filtered.status_code == 200
            assert [it["id"] for it in r_filtered.json()["items"]] == [a_triple]

            # 3. Combined filters on GET /api/assets
            r_assets_clean = client.get(
                "/api/assets",
                params={
                    "min_aesthetic": 7.5,
                    "exclude_blinks": "true",
                    "exclude_clutter": "true",
                },
            )
            assert r_assets_clean.status_code == 200
            assert {it["id"] for it in r_assets_clean.json()["items"]} == {a_triple, a_vis_only}

            r_assets_paris = client.get("/api/assets", params={"bbox": "48.5,49.0,2.0,2.6"})
            assert r_assets_paris.status_code == 200
            assert {it["id"] for it in r_assets_paris.json()["items"]} == {a_triple, a_blink}

            # 4. Malformed bbox returns 422 on BOTH /api/search and /api/assets
            for bad_bbox in ("48.5,49.0,2.0", "not,four,valid,floats", "95.0,96.0,2.0,3.0", "10,20,190,200", "nan,1,2,3"):
                assert client.get("/api/search", params={"bbox": bad_bbox}).status_code == 422
                assert client.get("/api/assets", params={"bbox": bad_bbox}).status_code == 422
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


def test_map_clusters_and_trip_route_endpoints(tmp_path: Path) -> None:
    """Verify GET /api/map/clusters (low/high zoom & filters) and GET /api/trips/{id}/route (+404)."""
    app, _, db = _make_app(tmp_path)
    try:
        lib_id = _insert_library(db, tmp_path / "trips")
        a_p1 = _insert_asset(
            db, lib_id, rel_path="2025/paris_1.jpg", captured_at_utc="2025-05-01T09:00:00Z", year=2025, month=5, day=1
        )
        a_p2 = _insert_asset(
            db, lib_id, rel_path="2025/paris_2.jpg", captured_at_utc="2025-05-01T14:00:00Z", year=2025, month=5, day=1
        )
        a_lyon = _insert_asset(
            db, lib_id, rel_path="2025/lyon_1.jpg", captured_at_utc="2025-05-03T11:00:00Z", year=2025, month=5, day=3
        )
        a_tokyo = _insert_asset(
            db, lib_id, rel_path="2024/tokyo_1.jpg", captured_at_utc="2024-10-12T18:00:00Z", year=2024, month=10, day=12
        )

        with db.write_tx() as conn:
            map_ocr_q.upsert_asset_gps_rtree(conn, a_p1, 48.8566, 2.3522)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_p2, 48.8606, 2.3376)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_lyon, 45.7640, 4.8357)
            map_ocr_q.upsert_asset_gps_rtree(conn, a_tokyo, 35.6762, 139.6503)
            conn.execute(
                """
                INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                VALUES
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Paris', 'France / Paris', 'exif_gps'),
                    (?, 'FR', 'France', 'Lyon', 'France / Lyon', 'exif_gps'),
                    (?, 'JP', 'Japan', 'Tokyo', 'Japan / Tokyo', 'exif_gps')
                """,
                (a_p1, a_p2, a_lyon, a_tokyo),
            )
            trip = cols_q.create_collection(conn, CollectionCreate(name="France 2025", kind="trip"))
            cols_q.add_collection_items(conn, trip.id, [a_lyon, a_p2, a_p1])

        with TestClient(app) as client:
            r_low = client.get("/api/map/clusters", params={"zoom": 4})
            assert r_low.status_code == 200
            low_body = r_low.json()
            assert low_body["total_geotagged"] == 4
            assert low_body["total_in_viewport"] == 4
            assert any(c["is_cluster"] and c["count"] >= 2 for c in low_body["clusters"])

            r_2024 = client.get(
                "/api/map/clusters",
                params={"zoom": 4, "year_min": 2024, "year_max": 2024, "library_id": lib_id},
            )
            assert r_2024.status_code == 200
            body_2024 = r_2024.json()
            assert body_2024["total_geotagged"] == 1
            assert len(body_2024["clusters"]) == 1
            assert body_2024["clusters"][0]["asset_id"] == a_tokyo
            assert body_2024["clusters"][0]["place_label"] == "Tokyo, Japan"

            r_high = client.get(
                "/api/map/clusters",
                params={
                    "min_lat": 48.80,
                    "max_lat": 48.90,
                    "min_lon": 2.25,
                    "max_lon": 2.45,
                    "zoom": 15,
                },
            )
            assert r_high.status_code == 200
            high_body = r_high.json()
            assert high_body["total_in_viewport"] == 2
            assert {c["asset_id"] for c in high_body["clusters"]} == {a_p1, a_p2}

            r_route = client.get(f"/api/trips/{trip.id}/route")
            assert r_route.status_code == 200
            route_body = r_route.json()
            assert route_body["collection_id"] == trip.id
            assert [p["asset_id"] for p in route_body["points"]] == [a_p1, a_p2, a_lyon]
            assert route_body["points"][0]["place_label"] == "Paris, France"
            assert route_body["points"][2]["place_label"] == "Lyon, France"

            assert client.get("/api/trips/999999/route").status_code == 404
    finally:
        db.close()


def test_sprint2a_settings_roundtrip(tmp_path: Path) -> None:
    """Verify Sprint 2A settings pass cleanly through GET/PATCH /api/settings and emit map_online_tiles SSE."""
    app, _, db = _make_app(tmp_path)
    try:
        published_events: list[tuple[str, dict[str, Any]]] = []
        orig_publish = app.state.event_hub.publish

        def _spy_publish(event: str, data: dict[str, Any]) -> None:
            published_events.append((event, data))
            orig_publish(event, data)

        app.state.event_hub.publish = _spy_publish

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            r_get = client.get("/api/settings")
            assert r_get.status_code == 200
            s0 = r_get.json()["settings"]
            assert s0["ocr_enabled"] == "true"
            assert s0["map_online_tiles"] == "false"
            assert s0["visual_embed_model"] == "Qdrant/clip-ViT-B-32-vision"
            assert s0["visual_text_model"] == "Qdrant/clip-ViT-B-32-text"

            r_patch = client.patch(
                "/api/settings",
                headers={CSRF_HEADER: csrf},
                json={
                    "updates": {
                        "ocr_enabled": "false",
                        "map_online_tiles": "true",
                        "visual_embed_model": "jinaai/jina-clip-v1",
                        "visual_text_model": "jinaai/jina-clip-v1",
                    }
                },
            )
            assert r_patch.status_code == 200
            s1 = r_patch.json()["settings"]
            assert s1["ocr_enabled"] == "false"
            assert s1["map_online_tiles"] == "true"
            assert s1["visual_embed_model"] == "jinaai/jina-clip-v1"
            assert s1["visual_text_model"] == "jinaai/jina-clip-v1"

            settings_events = [data for ev, data in published_events if ev == "settings_updated"]
            assert len(settings_events) >= 1
            assert settings_events[-1]["map_online_tiles"] is True

            r_get2 = client.get("/api/settings")
            assert r_get2.status_code == 200
            s2 = r_get2.json()["settings"]
            assert s2["ocr_enabled"] == "false"
            assert s2["map_online_tiles"] == "true"
            assert s2["visual_embed_model"] == "jinaai/jina-clip-v1"
            assert s2["visual_text_model"] == "jinaai/jina-clip-v1"
    finally:
        db.close()


def test_search_skips_clip_text_model_when_visual_index_empty(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify GET /api/search does not load CLIP text ONNX when vec_image_embeddings has 0 rows."""
    import mirrormere.worker.handlers.visual_embed as visual_embed_mod

    called = False

    def _fail_if_called(_text: str) -> bytes:
        nonlocal called
        called = True
        raise AssertionError("embed_visual_query_text should not be called on empty vec_image_embeddings")

    monkeypatch.setattr(visual_embed_mod, "embed_visual_query_text", _fail_if_called)

    app, _, db = _make_app(tmp_path, query_embedder=lambda _q: None, visual_query_embedder=None)
    try:
        lib_id = _insert_library(db, tmp_path / "empty_vis")
        aid = _insert_asset(db, lib_id, rel_path="2026/note.jpg", user_caption="Alpine glacier")
        with TestClient(app) as client:
            resp = client.get("/api/search", params={"q": "glacier", "mode": "hybrid"})
            assert resp.status_code == 200
            assert [it["id"] for it in resp.json()["items"]] == [aid]
            assert called is False
    finally:
        db.close()


def test_ocr_get_and_post_csrf_and_instant_search(tmp_path: Path) -> None:
    """Verify GET /api/assets/{id}/ocr, CSRF-protected POST /api/assets/{id}/ocr, and instant FTS search."""
    def fake_ocr_engine(_img: Any) -> tuple[list[list[Any]], list[float]]:
        return (
            [
                [
                    [[10.0, 10.0], [220.0, 10.0], [220.0, 40.0], [10.0, 40.0]],
                    "Chalet Wi-Fi: Edelweiss99",
                    0.98,
                ],
                [
                    [[10.0, 50.0], [180.0, 50.0], [180.0, 80.0], [10.0, 80.0]],
                    "Gate Code 4412",
                    0.95,
                ],
            ],
            [0.01, 0.01, 0.01],
        )

    app, _, db = _make_app(tmp_path, ocr_engine=fake_ocr_engine)
    try:
        lib_dir = tmp_path / "docs"
        lib_id = _insert_library(db, lib_dir, name="Docs")
        img_rel = "2026/wifi_card.jpg"
        img_path = lib_dir / img_rel
        img_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (320, 200), color=(240, 240, 240)).save(img_path, format="JPEG")

        asset_id = _insert_asset(db, lib_id, rel_path=img_rel)

        published_events: list[tuple[str, dict[str, Any]]] = []
        orig_publish = app.state.event_hub.publish

        def _spy_publish(event: str, data: dict[str, Any]) -> None:
            published_events.append((event, data))
            orig_publish(event, data)

        app.state.event_hub.publish = _spy_publish

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # 1. 404 on missing asset
            assert client.get("/api/assets/999999/ocr").status_code == 404
            assert (
                client.post("/api/assets/999999/ocr", headers={CSRF_HEADER: csrf}).status_code
                == 404
            )

            # 2. Empty OCR before scan
            r_empty = client.get(f"/api/assets/{asset_id}/ocr")
            assert r_empty.status_code == 200
            empty_body = r_empty.json()
            assert empty_body["asset_id"] == asset_id
            assert empty_body["full_text"] == ""
            assert empty_body["blocks"] == []

            # 3. POST without CSRF token is rejected with 403
            r_no_csrf = client.post(f"/api/assets/{asset_id}/ocr")
            assert r_no_csrf.status_code == 403

            # 4. POST with CSRF token executes process_asset_ocr using injected ocr_engine
            r_scan = client.post(f"/api/assets/{asset_id}/ocr", headers={CSRF_HEADER: csrf})
            assert r_scan.status_code == 200
            scan_body = r_scan.json()
            assert scan_body["asset_id"] == asset_id
            assert "Edelweiss99" in scan_body["full_text"]
            assert "Gate Code 4412" in scan_body["full_text"]
            assert len(scan_body["blocks"]) == 2
            assert scan_body["updated_at"] != ""

            # 4b. Verify asset_updated SSE event emitted
            ocr_events = [
                data for ev, data in published_events if ev == "asset_updated" and data.get("asset_id") == asset_id
            ]
            assert len(ocr_events) >= 1
            assert "Edelweiss99" in str(ocr_events[-1].get("ocr_full_text", ""))

            # 5. Subsequent GET returns persisted OCR
            r_after = client.get(f"/api/assets/{asset_id}/ocr")
            assert r_after.status_code == 200
            assert "Edelweiss99" in r_after.json()["full_text"]

            # 6. Extracted text immediately matches GET /api/search?q=...
            r_search = client.get("/api/search", params={"q": "Edelweiss99", "mode": "keyword"})
            assert r_search.status_code == 200
            assert [it["id"] for it in r_search.json()["items"]] == [asset_id]
    finally:
        db.close()
