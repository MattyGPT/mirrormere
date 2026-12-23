"""Comprehensive Milestone 2 tests for Hybrid Search, Bursts, Duplicates, Collections, Trips, Memories & CLI."""

from __future__ import annotations

import json
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import search as search_q
from mirrormere.models import CollectionOut


def _unit_vec(axis: int, dim: int = 384) -> bytes:
    arr = np.zeros(dim, dtype=np.float32)
    arr[axis] = 1.0
    return arr.tobytes()


def _make_m2_app(
    tmp_path: Path,
    *,
    query_embedder: Callable[[str], Any] | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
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
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        query_embedder=query_embedder,
    )
    return app, cfg, db


def _seed_library(db: Database, root_path: Path) -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        cur = conn.execute(
            "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
            ("TestLib", str(root_path.resolve())),
        )
        return int(cur.fetchone()["id"])


def _seed_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    captured_at_utc: str,
    year: int,
    month: int,
    day: int,
    rating: int = 0,
    flag: str = "none",
    media_type: str = "photo",
    user_caption: str | None = None,
    camera_model: str | None = None,
    lens_model: str | None = None,
    country_code: str | None = None,
    country_name: str | None = None,
    city_name: str | None = None,
    sharpness_score: float | None = None,
    burst_group_id: int | None = None,
    vec_axis: int | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")

    with db.write_tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, flag, user_caption, sharpness_score, burst_group_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'image/jpeg', 2048, 1700000000000000000,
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
                captured_at_utc,
                year,
                month,
                day,
                rating,
                flag,
                user_caption,
                sharpness_score,
                burst_group_id,
            ),
        )
        asset_id = int(cur.fetchone()["id"])

        if camera_model or lens_model:
            conn.execute(
                """
                INSERT INTO asset_metadata (
                    asset_id, camera_make, camera_model, lens_model,
                    raw_exif_json, extractor_version
                )
                VALUES (?, 'Sony', ?, ?, '{}', 'test-1')
                """,
                (asset_id, camera_model, lens_model),
            )

        if country_name or city_name:
            display_path = " > ".join(p for p in (country_name, city_name) if p)
            conn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_code, country_name, city_name, display_path, source
                )
                VALUES (?, ?, ?, ?, ?, 'exif_gps')
                """,
                (asset_id, country_code, country_name, city_name, display_path),
            )

        assets_q.sync_asset_search_doc(conn, asset_id)

        if vec_axis is not None:
            doc = conn.execute(
                "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
                (asset_id,),
            ).fetchone()
            search_q.upsert_text_embedding(
                conn,
                asset_id=asset_id,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=_unit_vec(vec_axis),
                doc_sha256=str(doc["doc_sha256"]),
                captured_year=year,
                library_id=library_id,
                media_type=media_type,
            )

    return asset_id


def test_hybrid_search_modes_facets_and_incremental_reembed(tmp_path: Path) -> None:
    def _fake_embedder(text: str) -> bytes:
        lower = text.lower()
        if "neon" in lower or "tokyo" in lower:
            return _unit_vec(0)
        if "alps" in lower or "mountain" in lower:
            return _unit_vec(1)
        return _unit_vec(2)

    app, _, db = _make_m2_app(tmp_path, query_embedder=_fake_embedder)
    lib_id = _seed_library(db, tmp_path / "photos")

    tokyo_id = _seed_asset(
        db,
        lib_id,
        rel_path="2024/tokyo_rain.jpg",
        captured_at_utc="2024-11-12T20:00:00Z",
        year=2024,
        month=11,
        day=12,
        rating=5,
        flag="pick",
        user_caption="Moody rainy neon alley",
        camera_model="ILCE-7M4",
        lens_model="FE 35mm F1.4 GM",
        country_code="JP",
        country_name="Japan",
        city_name="Tokyo",
        vec_axis=0,
    )
    alps_id = _seed_asset(
        db,
        lib_id,
        rel_path="2022/alps_sunrise.jpg",
        captured_at_utc="2022-07-08T06:30:00Z",
        year=2022,
        month=7,
        day=8,
        rating=3,
        user_caption="Alpine glacier sunrise",
        camera_model="X-T5",
        lens_model="XF 23mm F1.4",
        country_code="DE",
        country_name="Germany",
        city_name="Munich",
        vec_axis=1,
    )

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Hybrid RRF search with year BETWEEN + country + min_rating
            res = client.get(
                "/api/search",
                params={
                    "q": "neon",
                    "mode": "hybrid",
                    "year_min": 2023,
                    "year_max": 2025,
                    "country": "Japan",
                    "min_rating": 4,
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert body["mode"] == "hybrid"
            assert body["total_count"] == 1
            assert body["items"][0]["id"] == tokyo_id
            assert body["items"][0]["keyword_rank"] == 1
            assert body["items"][0]["semantic_rank"] == 1
            assert body["query_ms"] >= 0.0

            # 2. Semantic-only search finds axis-1 asset even without exact keyword overlap
            sem = client.get(
                "/api/search",
                params={"q": "mountain", "mode": "semantic", "year_min": 2020, "year_max": 2023},
            )
            assert sem.status_code == 200
            sem_body = sem.json()
            assert sem_body["mode"] == "semantic"
            assert sem_body["items"][0]["id"] == alps_id

            # 3. Keyword-only search
            kw = client.get("/api/search", params={"q": "glacier", "mode": "keyword"})
            assert kw.status_code == 200
            assert kw.json()["mode"] == "keyword"
            assert kw.json()["items"][0]["id"] == alps_id

            # 4. Facets endpoint
            facets = client.get("/api/search/facets").json()
            assert "ILCE-7M4" in facets["cameras"]
            assert "X-T5" in facets["cameras"]
            assert "Japan" in facets["countries"]
            assert "Germany" in facets["countries"]
            assert 2024 in facets["years"] and 2022 in facets["years"]

            # 5. PATCH user_caption triggers exactly 1 incremental text_embed job;
            #    re-patching identical caption does not enqueue a duplicate job.
            p1 = client.patch(
                f"/api/assets/{alps_id}",
                json={"user_caption": "Bavarian Alps misty dawn"},
                headers=headers,
            )
            assert p1.status_code == 200
            with db.read_conn() as conn:
                jobs_after_1 = conn.execute(
                    "SELECT id FROM jobs WHERE job_type = 'text_embed' AND asset_id = ?",
                    (alps_id,),
                ).fetchall()
            assert len(jobs_after_1) == 1

            # Clear job and patch identical caption -> doc_sha256 unchanged -> 0 new jobs
            with db.write_tx() as conn:
                conn.execute("DELETE FROM jobs WHERE job_type = 'text_embed'")
            p2 = client.patch(
                f"/api/assets/{alps_id}",
                json={"user_caption": "Bavarian Alps misty dawn"},
                headers=headers,
            )
            assert p2.status_code == 200
            with db.read_conn() as conn:
                jobs_after_2 = conn.execute(
                    "SELECT id FROM jobs WHERE job_type = 'text_embed' AND asset_id = ?",
                    (alps_id,),
                ).fetchall()
            assert len(jobs_after_2) == 0
    finally:
        db.close()


def test_bursts_collapse_pick_and_duplicates_resolve_with_csrf(tmp_path: Path) -> None:
    app, _, db = _make_m2_app(tmp_path)
    photos_dir = tmp_path / "photos"
    lib_id = _seed_library(db, photos_dir)
    dup_file = photos_dir / "dup_copy.jpg"
    dup_file.write_bytes(b"original-bytes-untouched")

    # Create a 3-frame burst group
    with db.write_tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO burst_groups (
                library_id, started_at_utc, ended_at_utc, frame_count
            )
            VALUES (?, '2025-05-01T10:00:00Z', '2025-05-01T10:00:02Z', 3)
            RETURNING id
            """,
            (lib_id,),
        )
        burst_id = int(cur.fetchone()["id"])

    f1 = _seed_asset(
        db,
        lib_id,
        rel_path="burst_1.jpg",
        captured_at_utc="2025-05-01T10:00:00Z",
        year=2025,
        month=5,
        day=1,
        sharpness_score=120.5,
        burst_group_id=burst_id,
    )
    f2 = _seed_asset(
        db,
        lib_id,
        rel_path="burst_2.jpg",
        captured_at_utc="2025-05-01T10:00:01Z",
        year=2025,
        month=5,
        day=1,
        sharpness_score=480.0,
        burst_group_id=burst_id,
    )
    f3 = _seed_asset(
        db,
        lib_id,
        rel_path="burst_3.jpg",
        captured_at_utc="2025-05-01T10:00:02Z",
        year=2025,
        month=5,
        day=1,
        sharpness_score=210.0,
        burst_group_id=burst_id,
    )
    with db.write_tx() as conn:
        conn.execute(
            "UPDATE burst_groups SET best_asset_id = ?, representative_asset_id = ? WHERE id = ?",
            (f2, f2, burst_id),
        )

    # Create an exact duplicate pair
    dup_primary = _seed_asset(
        db,
        lib_id,
        rel_path="dup_orig.jpg",
        captured_at_utc="2025-04-01T10:00:00Z",
        year=2025,
        month=4,
        day=1,
    )
    dup_secondary = _seed_asset(
        db,
        lib_id,
        rel_path="dup_copy.jpg",
        captured_at_utc="2025-04-01T10:00:00Z",
        year=2025,
        month=4,
        day=1,
    )
    with db.write_tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO asset_pairs (
                primary_asset_id, secondary_asset_id, pair_type, distance
            )
            VALUES (?, ?, 'exact_duplicate', 0.0)
            RETURNING id
            """,
            (dup_primary, dup_secondary),
        )
        pair_id = int(cur.fetchone()["id"])

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Timeline burst collapse hides non-winners
            uncollapsed = client.get("/api/assets?collapse_bursts=false").json()
            assert uncollapsed["total_count"] == 5

            collapsed = client.get("/api/assets?collapse_bursts=true").json()
            assert collapsed["total_count"] == 3
            ids_collapsed = {item["id"] for item in collapsed["items"]}
            assert f2 in ids_collapsed
            assert f1 not in ids_collapsed and f3 not in ids_collapsed

            # 2. GET burst group detail
            detail = client.get(f"/api/bursts/{burst_id}")
            assert detail.status_code == 200
            assert detail.json()["group"]["best_asset_id"] == f2
            assert len(detail.json()["frames"]) == 3

            # 3. CSRF enforced on POST /api/bursts/{id}/pick
            assert client.post(f"/api/bursts/{burst_id}/pick", json={"asset_id": f3}).status_code == 403

            picked = client.post(
                f"/api/bursts/{burst_id}/pick",
                json={"asset_id": f3},
                headers=headers,
            )
            assert picked.status_code == 200
            assert picked.json()["group"]["best_asset_id"] == f3
            winner_frame = next(fr for fr in picked.json()["frames"] if fr["id"] == f3)
            assert winner_frame["is_best"] is True
            assert winner_frame["flag"] == "pick"

            # 4. POST /api/bursts/recompute enqueues job
            assert client.post("/api/bursts/recompute").status_code == 403
            recomp = client.post("/api/bursts/recompute", headers=headers)
            assert recomp.status_code == 200
            assert recomp.json()["status"] == "queued"
            assert isinstance(recomp.json()["job_id"], int)

            # 5. GET /api/duplicates & non-destructive resolve
            dups = client.get("/api/duplicates?type=exact").json()
            assert dups["total_count"] == 1
            assert dups["items"][0]["pair_id"] == pair_id

            assert (
                client.post(
                    f"/api/duplicates/{pair_id}/resolve",
                    json={"action": "hide_secondary"},
                ).status_code
                == 403
            )

            resolved = client.post(
                f"/api/duplicates/{pair_id}/resolve",
                json={"action": "hide_secondary"},
                headers=headers,
            )
            assert resolved.status_code == 200
            assert resolved.json() == {"pair_id": pair_id, "status": "hidden_secondary"}
            # Original file on disk is strictly untouched
            assert dup_file.read_bytes() == b"original-bytes-untouched"
            # Unresolved list is now empty
            assert client.get("/api/duplicates?type=all").json()["total_count"] == 0
    finally:
        db.close()


def test_collections_smart_ast_trips_and_on_this_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, db = _make_m2_app(tmp_path)
    lib_id = _seed_library(db, tmp_path / "photos")

    a1 = _seed_asset(
        db,
        lib_id,
        rel_path="2023/dec18_a.jpg",
        captured_at_utc="2023-12-18T14:00:00Z",
        year=2023,
        month=12,
        day=18,
        rating=5,
        country_code="DE",
        country_name="Germany",
        city_name="Munich",
    )
    a2 = _seed_asset(
        db,
        lib_id,
        rel_path="2021/dec18_b.jpg",
        captured_at_utc="2021-12-18T09:00:00Z",
        year=2021,
        month=12,
        day=18,
        rating=2,
        country_code="US",
        country_name="United States",
        city_name="Seattle",
    )

    # Provide a fake trips detector module so API route works cleanly regardless of worker state
    fake_trips_mod = types.ModuleType("mirrormere.worker.handlers.trips")

    def _fake_detect_trips(_db: Database, *, library_id: int | None = None) -> list[CollectionOut]:
        return [
            CollectionOut(
                id=99,
                name="Munich — Dec 2023",
                kind="trip",
                asset_count=1,
                cover_urls=[f"/media/proxy/{a1}/micro_320"],
                trip_start_utc="2023-12-18T14:00:00Z",
                trip_end_utc="2023-12-18T14:00:00Z",
                trip_location_label="Munich, Germany",
                updated_at="2026-12-18T00:00:00Z",
            )
        ]

    fake_trips_mod.detect_trips = _fake_detect_trips  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mirrormere.worker.handlers.trips", fake_trips_mod)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Invalid Smart AST / SQL injection attempt rejected with 422
            bad_ast = client.post(
                "/api/collections",
                json={
                    "name": "Bad Smart",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [{"field": "rating; DROP TABLE assets;--", "op": "eq", "value": 5}],
                    },
                },
                headers=headers,
            )
            assert bad_ast.status_code == 422

            bad_op = client.post(
                "/api/collections",
                json={
                    "name": "Bad Op",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [{"field": "rating", "op": "contains", "value": 5}],
                    },
                },
                headers=headers,
            )
            assert bad_op.status_code == 422

            # 2. Valid Smart Collection dynamically evaluates matching assets
            smart = client.post(
                "/api/collections",
                json={
                    "name": "Top Germany",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [
                            {"field": "country", "op": "eq", "value": "Germany"},
                            {"field": "rating", "op": "gte", "value": 4},
                        ],
                    },
                },
                headers=headers,
            )
            assert smart.status_code == 201
            smart_id = smart.json()["id"]
            assert smart.json()["asset_count"] == 1

            smart_assets = client.get(f"/api/collections/{smart_id}/assets").json()
            assert smart_assets["total_count"] == 1
            assert smart_assets["items"][0]["id"] == a1

            # 3. Manual collection CRUD + add/reorder/remove
            manual = client.post(
                "/api/collections",
                json={"name": "Favorites", "kind": "manual"},
                headers=headers,
            )
            assert manual.status_code == 201
            manual_id = manual.json()["id"]

            add_res = client.post(
                f"/api/collections/{manual_id}/items",
                json={"asset_ids": [a1, a2]},
                headers=headers,
            )
            assert add_res.status_code == 200
            assert add_res.json()["added"] == 2

            # Reorder a2 before a1
            reord = client.post(
                f"/api/collections/{manual_id}/reorder",
                json={"asset_id": a2, "before_asset_id": a1},
                headers=headers,
            )
            assert reord.status_code == 200
            man_assets = client.get(f"/api/collections/{manual_id}/assets").json()["items"]
            assert [item["id"] for item in man_assets] == [a2, a1]

            # Update & remove item
            upd = client.patch(
                f"/api/collections/{manual_id}",
                json={"name": "Best Favorites"},
                headers=headers,
            )
            assert upd.status_code == 200 and upd.json()["name"] == "Best Favorites"

            assert (
                client.delete(
                    f"/api/collections/{manual_id}/items/{a2}",
                    headers=headers,
                ).status_code
                == 204
            )
            assert client.get(f"/api/collections/{manual_id}/assets").json()["total_count"] == 1

            # List collections filtered by kind
            smart_list = client.get("/api/collections?kind=smart").json()["items"]
            assert len(smart_list) == 1 and smart_list[0]["id"] == smart_id

            # Delete manual collection
            assert client.delete(f"/api/collections/{manual_id}", headers=headers).status_code == 204

            # 4. POST /api/trips/detect (CSRF required)
            assert client.post("/api/trips/detect").status_code == 403
            trips = client.post("/api/trips/detect", headers=headers)
            assert trips.status_code == 200
            assert trips.json()["detected_count"] == 1
            assert trips.json()["trips"][0]["trip_location_label"] == "Munich, Germany"

            # 5. On This Day + Dismiss
            otd = client.get("/api/memories/on-this-day?month=12&day=18").json()
            assert otd["month"] == 12 and otd["day"] == 18
            years = [g["year"] for g in otd["groups"]]
            assert years == [2023, 2021]

            assert client.post("/api/memories/dismiss", json={"memory_key": "2023-12-18"}).status_code == 403
            dis = client.post(
                "/api/memories/dismiss",
                json={"memory_key": "2023-12-18"},
                headers=headers,
            )
            assert dis.status_code == 200 and dis.json() == {"ok": True}

            otd2 = client.get("/api/memories/on-this-day?month=12&day=18").json()
            assert [g["year"] for g in otd2["groups"]] == [2021]

            # 6. Undismiss On This Day memory persists across reloads (CSRF required)
            assert (
                client.post(
                    "/api/memories/on-this-day/undismiss",
                    json={"memory_key": "2023-12-18"},
                ).status_code
                == 403
            )
            undis = client.post(
                "/api/memories/on-this-day/undismiss",
                json={"memory_key": "2023-12-18"},
                headers=headers,
            )
            assert undis.status_code == 200
            assert undis.json()["ok"] is True
            assert undis.json()["removed"] is True

            otd3 = client.get("/api/memories/on-this-day?month=12&day=18").json()
            assert [g["year"] for g in otd3["groups"]] == [2023, 2021]
    finally:
        db.close()


def test_smart_collection_exclude_blinks_and_exclude_clutter(tmp_path: Path) -> None:
    """Smart Collections accept & evaluate exclude_blinks and exclude_clutter rules cleanly."""
    app, _, db = _make_m2_app(tmp_path)
    lib_id = _seed_library(db, tmp_path / "photos")

    clean_id = _seed_asset(
        db,
        lib_id,
        rel_path="2025/clean_portrait.jpg",
        captured_at_utc="2025-06-10T12:00:00Z",
        year=2025,
        month=6,
        day=10,
        rating=5,
    )
    blink_id = _seed_asset(
        db,
        lib_id,
        rel_path="2025/blinking_portrait.jpg",
        captured_at_utc="2025-06-10T12:01:00Z",
        year=2025,
        month=6,
        day=10,
        rating=4,
    )
    clutter_id = _seed_asset(
        db,
        lib_id,
        rel_path="2025/receipt_screenshot.png",
        captured_at_utc="2025-06-10T12:02:00Z",
        year=2025,
        month=6,
        day=10,
        rating=1,
    )

    from mirrormere.db.queries.faces import ensure_face_model_config

    with db.write_tx() as conn:
        mc_id = ensure_face_model_config(conn)
        conn.execute(
            "UPDATE assets SET is_clutter_candidate = 1 WHERE id = ?",
            (clutter_id,),
        )
        conn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, det_score, quality_score, embedding_f32, is_blinking
            )
            VALUES (?, ?, 0.1, 0.1, 0.2, 0.2, '[]', 0.99, 0.9, ?, 1)
            """,
            (blink_id, mc_id, b"\x00" * (512 * 4)),
        )

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Exclude both blinks and clutter
            res = client.post(
                "/api/collections",
                json={
                    "name": "Clean Keepers",
                    "kind": "smart",
                    "smart_query_json": {
                        "match": "all",
                        "rules": [
                            {"field": "exclude_blinks", "op": "eq", "value": True},
                            {"field": "exclude_clutter", "op": "eq", "value": True},
                        ],
                    },
                },
                headers=headers,
            )
            assert res.status_code == 201, res.text
            col_id = res.json()["id"]
            assert res.json()["asset_count"] == 1

            items = client.get(f"/api/collections/{col_id}/assets").json()["items"]
            assert [it["id"] for it in items] == [clean_id]

            # Update rule to only exclude clutter (should include blink_id + clean_id)
            upd = client.patch(
                f"/api/collections/{col_id}",
                json={
                    "smart_query_json": {
                        "match": "all",
                        "rules": [
                            {"field": "exclude_blinks", "op": "eq", "value": False},
                            {"field": "exclude_clutter", "op": "eq", "value": True},
                        ],
                    }
                },
                headers=headers,
            )
            assert upd.status_code == 200
            assert upd.json()["asset_count"] == 2
            items2 = client.get(f"/api/collections/{col_id}/assets").json()["items"]
            assert {it["id"] for it in items2} == {clean_id, blink_id}
    finally:
        db.close()


def test_cli_search_json_and_filters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(tmp_path / "config"))

    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    try:
        lib_id = _seed_library(db, tmp_path / "photos")
        munich_id = _seed_asset(
            db,
            lib_id,
            rel_path="2024/munich_beer_garden.jpg",
            captured_at_utc="2024-08-15T17:00:00Z",
            year=2024,
            month=8,
            day=15,
            rating=5,
            user_caption="Sunny afternoon in Munich",
            country_code="DE",
            country_name="Germany",
            city_name="Munich",
        )
        _seed_asset(
            db,
            lib_id,
            rel_path="2019/rainy_seattle.jpg",
            captured_at_utc="2019-03-10T11:00:00Z",
            year=2019,
            month=3,
            day=10,
            rating=2,
            user_caption="Coffee shop in Seattle",
            country_code="US",
            country_name="United States",
            city_name="Seattle",
        )
    finally:
        db.close()

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "search",
            "munich",
            "--mode",
            "keyword",
            "--year-min",
            "2023",
            "--year-max",
            "2025",
            "--country",
            "Germany",
            "--min-rating",
            "4",
            "--limit",
            "10",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["mode"] == "keyword"
    assert data["total_count"] == 1
    assert data["items"][0]["id"] == munich_id

    # Invalid mode exits with code 2
    bad = runner.invoke(cli_app, ["search", "munich", "--mode", "bogus"])
    assert bad.exit_code == 2
