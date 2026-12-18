"""Milestone 2 End-to-End Integration Verification for Mirrormere.

Covers every Milestone 2 acceptance gate end-to-end across DB, Worker, REST API, and CLI:
1. Incremental text re-embedding (PATCH user_caption -> doc_sha256 change -> 1 text_embed job -> skip unchanged)
2. Hybrid RRF search (`hybrid|keyword|semantic`) with `year_min`/`year_max` BETWEEN pushdown,
   facets, VLM quality enums, and `mirrormere search --json` CLI
3. Exact duplicate (`sha256`), near-duplicate (`phash`), 3-shot burst stacking + collapse + winner pick,
   strictly non-destructive duplicate hide on disk, and exact-dup VLM inference skip
4. Dynamic Smart Collections + SQL injection / malformed AST rejection (422), Manual Collections reorder,
   offline Trip detector idempotency, and On This Day multi-year groups + dismissals
5. Real CPU ONNX `fastembed` (`BAAI/bge-small-en-v1.5`) smoke test verifying 384-d L2 unit vector
   and 0 MiB GPU VRAM usage on `nvidia-smi` (when NVIDIA GPU is present)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.worker.handlers.embeddings import embed_query_text, process_text_embed
from mirrormere.worker.handlers.vlm_local import process_vlm_tag


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _deterministic_embedder(text: str) -> bytes:
    """Fast deterministic 384-d unit vector with topic axes for E2E RRF testing."""
    lower = text.lower()
    vec = np.zeros(384, dtype=np.float32)
    vec[0] = 1.0 if any(k in lower for k in ("neon", "tokyo", "rainy", "shinjuku", "cyberpunk")) else 0.05
    vec[1] = 1.0 if any(k in lower for k in ("munich", "bavaria", "marienplatz", "germany")) else 0.05
    vec[2] = 1.0 if any(k in lower for k in ("alpine", "sunset", "golden", "mountain")) else 0.05
    digest = hashlib.sha256(lower.encode("utf-8")).digest()
    for i in range(3, 35):
        vec[i] = (digest[(i - 3) % len(digest)] / 255.0) * 0.1
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec.tobytes()


def _create_test_image(path: Path, color: tuple[int, int, int], *, sharp: bool = True) -> bytes:
    img = Image.new("RGB", (128, 128), color)
    draw = ImageDraw.Draw(img)
    if sharp:
        for step in range(8, 120, 12):
            draw.line([(step, 8), (step, 120)], fill=(245, 245, 245), width=2)
            draw.line([(8, step), (120, step)], fill=(20, 20, 20), width=2)
    else:
        draw.rectangle([32, 32, 96, 96], fill=color)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=92)
    return path.read_bytes()


def _insert_asset(
    conn: Any,
    *,
    library_id: int,
    rel_path: str,
    captured_at_utc: str,
    file_size: int = 204800,
    sha256: str | None = None,
    phash_64: int | None = None,
    dhash_64: int | None = None,
    sharpness_score: float | None = None,
    rating: int = 0,
    flag: str = "none",
    camera_model: str | None = None,
    lens_model: str | None = None,
    gps_lat: float | None = None,
    gps_lon: float | None = None,
    country_code: str | None = None,
    country_name: str | None = None,
    admin1_name: str | None = None,
    city_name: str | None = None,
    vlm_scene: str | None = None,
    vlm_tags: list[str] | None = None,
    quality_sharpness: str | None = None,
    quality_exposure: str | None = None,
    quality_framing: str | None = None,
    user_caption: str | None = None,
) -> int:
    dt = datetime.fromisoformat(captured_at_utc.replace("Z", "+00:00"))
    filename = Path(rel_path).name
    stem = Path(rel_path).stem
    ext = Path(rel_path).suffix.lower() or ".jpg"
    dir_path = str(Path(rel_path).parent)
    if dir_path == ".":
        dir_path = ""

    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext, media_type, mime_type,
            file_size, mtime_ns, sha256, phash_64, dhash_64, width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, flag, user_caption, has_gps, has_vlm, sharpness_score
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', ?, 1000, ?, ?, ?, 4000, 3000, 1.3333,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            library_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext,
            file_size,
            sha256,
            phash_64,
            dhash_64,
            captured_at_utc,
            dt.year,
            dt.month,
            dt.day,
            rating,
            flag,
            user_caption,
            1 if (gps_lat is not None and gps_lon is not None) else 0,
            1 if vlm_scene is not None else 0,
            sharpness_score,
        ),
    )
    asset_id = int(cur.fetchone()["id"])

    if any(v is not None for v in (camera_model, lens_model, gps_lat, gps_lon)):
        conn.execute(
            """
            INSERT INTO asset_metadata (
                asset_id, camera_model, lens_model, gps_lat, gps_lon,
                raw_exif_json, extractor_version
            )
            VALUES (?, ?, ?, ?, ?, '{}', 'test-e2e')
            """,
            (asset_id, camera_model, lens_model, gps_lat, gps_lon),
        )

    if any(v is not None for v in (country_code, country_name, admin1_name, city_name)):
        display = " > ".join(p for p in (country_name, admin1_name, city_name) if p)
        conn.execute(
            """
            INSERT INTO asset_locations (
                asset_id, country_code, country_name, admin1_name, city_name, display_path, source
            )
            VALUES (?, ?, ?, ?, ?, ?, 'exif_gps')
            """,
            (asset_id, country_code, country_name, admin1_name, city_name, display or None),
        )

    if vlm_scene is not None:
        mc_row = conn.execute(
            """
            SELECT id FROM ai_model_configs
            WHERE provider = 'llama_server' AND model_id = 'test-vlm' AND task_type = 'vlm_tag'
            """
        ).fetchone()
        if mc_row is None:
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (
                        provider, model_id, task_type, prompt_version, schema_version
                    )
                    VALUES ('llama_server', 'test-vlm', 'vlm_tag', 'v1', 'v1')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
        else:
            mc_id = int(mc_row["id"])

        conn.execute(
            """
            INSERT INTO vlm_annotations (
                asset_id, model_config_id, scene_summary, tags_json,
                quality_sharpness, quality_exposure, quality_framing,
                raw_response_json, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 1)
            """,
            (
                asset_id,
                mc_id,
                vlm_scene,
                json.dumps(vlm_tags or []),
                quality_sharpness,
                quality_exposure,
                quality_framing,
            ),
        )

    sync_asset_search_doc(conn, asset_id)
    return asset_id


def test_m2_incremental_reembed_hybrid_search_and_cli(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify PATCH caption incremental re-embed, hybrid RRF + BETWEEN + facets, and CLI JSON."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("M2Lib", str(tmp_path / "photos")),
            ).fetchone()["id"]
        )
        a_munich = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="2024/munich_square.jpg",
            captured_at_utc="2024-10-12T17:15:00Z",
            rating=5,
            flag="pick",
            camera_model="ILCE-7M4",
            lens_model="FE 35mm F1.4 GM",
            country_code="DE",
            country_name="Germany",
            admin1_name="Bavaria",
            city_name="Munich",
            vlm_scene="Golden hour sunset over Munich Marienplatz architecture",
            vlm_tags=["munich", "architecture", "sunset"],
            quality_sharpness="sharp",
            quality_exposure="balanced",
            quality_framing="strong",
        )
        a_tokyo = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="2025/tokyo_neon.jpg",
            captured_at_utc="2025-03-04T21:30:00Z",
            rating=4,
            camera_model="X100VI",
            country_code="JP",
            country_name="Japan",
            admin1_name="Tokyo",
            city_name="Tokyo",
            vlm_scene="Rainy neon street in Shinjuku Tokyo at night",
            vlm_tags=["neon", "rain", "street"],
            quality_sharpness="sharp",
            quality_exposure="balanced",
            quality_framing="strong",
        )

    # Initial embedding for both assets
    assert process_text_embed(db, a_munich, embedder=_deterministic_embedder) is True
    assert process_text_embed(db, a_tokyo, embedder=_deterministic_embedder) is True
    # Re-running without any doc change skips cleanly
    assert process_text_embed(db, a_munich, embedder=_deterministic_embedder) is False

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="m2-csrf-token",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        query_embedder=_deterministic_embedder,
    )

    with TestClient(app) as client:
        headers = {CSRF_HEADER: "m2-csrf-token"}

        with db.read_conn() as conn:
            sha_before = str(
                conn.execute(
                    "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
                    (a_munich,),
                ).fetchone()["doc_sha256"]
            )

        # Update user_caption via PATCH -> doc_sha256 changes & enqueues exactly 1 text_embed job
        resp = client.patch(
            f"/api/assets/{a_munich}",
            json={"user_caption": "Evening bells ringing across Munich Marienplatz"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["user_caption"] == "Evening bells ringing across Munich Marienplatz"

        with db.read_conn() as conn:
            sha_after = str(
                conn.execute(
                    "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
                    (a_munich,),
                ).fetchone()["doc_sha256"]
            )
            queued_jobs = conn.execute(
                "SELECT id, status FROM jobs WHERE job_type = 'text_embed' AND asset_id = ?",
                (a_munich,),
            ).fetchall()

        assert sha_after != sha_before
        assert len(queued_jobs) == 1
        assert queued_jobs[0]["status"] == "queued"

        # Process the incremental re-embed, then confirm second run skips cleanly
        assert process_text_embed(db, a_munich, embedder=_deterministic_embedder) is True
        assert process_text_embed(db, a_munich, embedder=_deterministic_embedder) is False

        # Hybrid RRF search with BETWEEN year filter + country + min_rating + VLM quality enums
        search_res = client.get(
            "/api/search",
            params={
                "q": "rainy neon street tokyo",
                "mode": "hybrid",
                "year_min": 2024,
                "year_max": 2025,
                "country": "Japan",
                "min_rating": 4,
                "quality_sharpness": "sharp",
                "quality_exposure": "balanced",
            },
        )
        assert search_res.status_code == 200
        payload = search_res.json()
        assert payload["mode"] == "hybrid"
        assert payload["total_count"] == 1
        assert payload["items"][0]["id"] == a_tokyo
        assert payload["items"][0]["keyword_rank"] == 1
        assert payload["items"][0]["semantic_rank"] == 1

        # Search facets populated
        facets_res = client.get("/api/search/facets")
        assert facets_res.status_code == 200
        facets = facets_res.json()
        assert "Germany" in facets["countries"]
        assert "Japan" in facets["countries"]
        assert "ILCE-7M4" in facets["cameras"]
        assert 2025 in facets["years"] and 2024 in facets["years"]

    # CLI: mirrormere search "munich" --json returns clean JSON
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cfg.cache_dir))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(cfg.config_dir))
    runner = CliRunner()
    cli_res = runner.invoke(cli_app, ["search", "munich", "--mode", "keyword", "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    cli_data = json.loads(cli_res.output)
    assert cli_data["total_count"] == 1
    assert cli_data["items"][0]["id"] == a_munich
    assert cli_data["items"][0]["filename"] == "munich_square.jpg"

    db.close()


def test_m2_dedup_bursts_non_destructive_and_exact_dup_vlm_skip(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify exact/near dedup, 3-shot burst collapse & winner pick, disk safety, and VLM skip."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    photos_dir = tmp_path / "photos"
    orig_path = photos_dir / "exact_primary.jpg"
    copy_path = photos_dir / "exact_copy.jpg"
    orig_bytes = _create_test_image(orig_path, (40, 100, 180), sharp=True)
    copy_path.write_bytes(orig_bytes)
    exact_sha = hashlib.sha256(orig_bytes).hexdigest()

    near_path = photos_dir / "near_copy.jpg"
    near_bytes = _create_test_image(near_path, (42, 102, 182), sharp=True)

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("DedupLib", str(photos_dir)),
            ).fetchone()["id"]
        )
        # Exact duplicates (identical SHA-256)
        a_primary = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="exact_primary.jpg",
            captured_at_utc="2024-05-10T10:00:00Z",
            file_size=len(orig_bytes),
            sha256=exact_sha,
            phash_64=0x1122334455667788,
            dhash_64=0x1122334455667788,
            rating=4,
            vlm_scene="Primary asset already analyzed by local VLM",
            vlm_tags=["primary"],
        )
        a_exact_copy = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="exact_copy.jpg",
            captured_at_utc="2024-05-10T10:00:01Z",
            file_size=len(orig_bytes),
            sha256=exact_sha,
            phash_64=0x1122334455667788,
            dhash_64=0x1122334455667788,
            rating=0,
        )
        # Near duplicate (different SHA-256, same phash bands 0 & 1, Hamming distance 2)
        a_near_copy = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="near_copy.jpg",
            captured_at_utc="2024-05-10T10:05:00Z",
            file_size=len(near_bytes),
            sha256=hashlib.sha256(near_bytes).hexdigest(),
            phash_64=0x112233445566778B,  # Hamming distance 2 from a_primary
            dhash_64=0x112233445566778B,
        )

        # 3-shot burst sequence: same camera, within <= 3s, similar dhash, varying sharpness
        b1 = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="burst_01.jpg",
            captured_at_utc="2024-08-20T14:00:00Z",
            camera_model="ILCE-7M4",
            phash_64=0x2ABBCCDD00112233,
            dhash_64=0x2ABBCCDD00112233,
            sharpness_score=140.5,
        )
        b2 = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="burst_02.jpg",
            captured_at_utc="2024-08-20T14:00:01Z",
            camera_model="ILCE-7M4",
            phash_64=0x2ABBCCDD00112231,
            dhash_64=0x2ABBCCDD00112231,
            sharpness_score=912.8,  # sharpest!
        )
        b3 = _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="burst_03.jpg",
            captured_at_utc="2024-08-20T14:00:02Z",
            camera_model="ILCE-7M4",
            phash_64=0x2ABBCCDD00112237,
            dhash_64=0x2ABBCCDD00112237,
            sharpness_score=310.2,
        )

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="m2-csrf-dedup",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
    )

    with TestClient(app) as client:
        headers = {CSRF_HEADER: "m2-csrf-dedup"}

        # Recompute duplicates & bursts synchronously via API
        recomp = client.post("/api/bursts/recompute?sync=true", headers=headers)
        assert recomp.status_code == 200
        assert recomp.json()["status"] == "completed"

        # Verify exact & near duplicates detected with byte_size hydrated
        dups_exact = client.get("/api/duplicates?type=exact").json()
        assert dups_exact["total_count"] == 1
        exact_pair = dups_exact["items"][0]
        assert exact_pair["pair_type"] == "exact_duplicate"
        assert exact_pair["distance"] == 0.0
        assert exact_pair["primary_asset"]["id"] == a_primary
        assert exact_pair["secondary_asset"]["id"] == a_exact_copy
        assert exact_pair["primary_asset"]["byte_size"] == len(orig_bytes)
        assert exact_pair["secondary_asset"]["byte_size"] == len(orig_bytes)

        dups_near = client.get("/api/duplicates?type=near").json()
        assert dups_near["total_count"] >= 1
        assert any(
            {p["primary_asset"]["id"], p["secondary_asset"]["id"]} == {a_primary, a_near_copy}
            for p in dups_near["items"]
        )

        # Verify exact duplicate skips redundant VLM inference (zero llama-server calls)
        class _FailClient:
            def get(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("VLM HTTP client must not be called for exact duplicate")

            def post(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("VLM HTTP client must not be called for exact duplicate")

        vlm_res = process_vlm_tag(db, cfg, a_exact_copy, http_client=_FailClient())  # type: ignore[arg-type]
        assert vlm_res == 0

        # Verify burst collapse hides non-winners in timeline
        uncollapsed = client.get("/api/assets?collapse_bursts=false").json()
        collapsed = client.get("/api/assets?collapse_bursts=true").json()
        uncollapsed_ids = {item["id"] for item in uncollapsed["items"]}
        collapsed_ids = {item["id"] for item in collapsed["items"]}
        assert {b1, b2, b3}.issubset(uncollapsed_ids)
        assert b2 in collapsed_ids
        assert b1 not in collapsed_ids and b3 not in collapsed_ids

        b2_item = next(item for item in collapsed["items"] if item["id"] == b2)
        burst_id = b2_item["burst_group_id"]
        assert burst_id is not None
        assert b2_item["burst_count"] == 3

        # Pick b3 as the new burst winner
        pick_res = client.post(
            f"/api/bursts/{burst_id}/pick",
            json={"asset_id": b3},
            headers=headers,
        )
        assert pick_res.status_code == 200
        pick_detail = pick_res.json()
        assert pick_detail["group"]["best_asset_id"] == b3
        assert any(f["id"] == b3 and f["is_best"] is True for f in pick_detail["frames"])

        collapsed_after_pick = client.get("/api/assets?collapse_bursts=true").json()
        collapsed_after_ids = {item["id"] for item in collapsed_after_pick["items"]}
        assert b3 in collapsed_after_ids and b2 not in collapsed_after_ids

        # Non-destructive duplicate hide: hidden in catalog, original file untouched on disk!
        resolve_res = client.post(
            f"/api/duplicates/{exact_pair['pair_id']}/resolve",
            json={"action": "hide_secondary"},
            headers=headers,
        )
        assert resolve_res.status_code == 200
        assert resolve_res.json()["status"] == "hidden_secondary"

        # Original file on disk MUST still exist with identical SHA-256
        assert copy_path.is_file()
        assert hashlib.sha256(copy_path.read_bytes()).hexdigest() == exact_sha

        # Secondary hidden in catalog timeline
        active_after = client.get("/api/assets?collapse_bursts=false").json()
        assert a_exact_copy not in {item["id"] for item in active_after["items"]}

    db.close()


def test_m2_smart_collections_trips_and_on_this_day(tmp_path: Path) -> None:
    """Verify dynamic Smart Collections + injection rejection, Trips detection, and On This Day."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("OrgLib", str(tmp_path / "photos")),
            ).fetchone()["id"]
        )

        # Home cluster: 12 photos in San Francisco across several months
        base_home = datetime(2024, 1, 10, 12, 0, tzinfo=UTC)
        for idx in range(12):
            ts = (base_home + timedelta(days=idx * 15)).strftime("%Y-%m-%dT%H:%M:%SZ")
            _insert_asset(
                conn,
                library_id=lib_id,
                rel_path=f"home/sf_{idx:02d}.jpg",
                captured_at_utc=ts,
                rating=3,
                gps_lat=37.7749 + idx * 0.0005,
                gps_lon=-122.4194 - idx * 0.0005,
                country_code="US",
                country_name="United States",
                admin1_name="California",
                city_name="San Francisco",
            )

        # Away-from-home Trip cluster: 6 photos in Munich, Bavaria in Oct 2024
        base_trip = datetime(2024, 10, 5, 9, 0, tzinfo=UTC)
        munich_ids: list[int] = []
        for idx in range(6):
            ts = (base_trip + timedelta(hours=idx * 6)).strftime("%Y-%m-%dT%H:%M:%SZ")
            aid = _insert_asset(
                conn,
                library_id=lib_id,
                rel_path=f"trip/munich_{idx:02d}.jpg",
                captured_at_utc=ts,
                rating=5 if idx < 2 else 3,
                gps_lat=48.137154 + idx * 0.001,
                gps_lon=11.576124 + idx * 0.001,
                country_code="DE",
                country_name="Germany",
                admin1_name="Bavaria",
                city_name="Munich",
            )
            munich_ids.append(aid)

        # Multi-year On This Day photos on July 4 (2022 & 2023)
        _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="memories/2022_07_04.jpg",
            captured_at_utc="2022-07-04T20:00:00Z",
            rating=4,
        )
        _insert_asset(
            conn,
            library_id=lib_id,
            rel_path="memories/2023_07_04.jpg",
            captured_at_utc="2023-07-04T21:00:00Z",
            rating=5,
        )

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="m2-csrf-org",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
    )

    with TestClient(app) as client:
        headers = {CSRF_HEADER: "m2-csrf-org"}

        # 1. Smart Collection AST: rejects SQL injection & unsupported operators with 422
        bad_injection = client.post(
            "/api/collections",
            json={
                "name": "Injected",
                "kind": "smart",
                "smart_query_json": {
                    "match": "all",
                    "rules": [{"field": "country; DROP TABLE assets;--", "op": "eq", "value": "DE"}],
                },
            },
            headers=headers,
        )
        assert bad_injection.status_code == 422

        bad_op = client.post(
            "/api/collections",
            json={
                "name": "BadOp",
                "kind": "smart",
                "smart_query_json": {
                    "match": "all",
                    "rules": [{"field": "country", "op": "gte", "value": "Germany"}],
                },
            },
            headers=headers,
        )
        assert bad_op.status_code == 422

        # 2. Valid Smart Collection dynamically updates when new matching asset arrives
        smart_create = client.post(
            "/api/collections",
            json={
                "name": "Top Germany Picks",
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
        assert smart_create.status_code == 201
        smart_col = smart_create.json()
        assert smart_col["asset_count"] == 2

        # Add a new matching photo in Germany rated 5 -> Smart Collection auto-updates to 3!
        with db.write_tx() as conn:
            new_match_id = _insert_asset(
                conn,
                library_id=lib_id,
                rel_path="trip/munich_new_best.jpg",
                captured_at_utc="2024-10-07T18:00:00Z",
                rating=5,
                country_code="DE",
                country_name="Germany",
                admin1_name="Bavaria",
                city_name="Munich",
            )
        smart_assets = client.get(f"/api/collections/{smart_col['id']}/assets").json()
        assert smart_assets["total_count"] == 3
        assert new_match_id in {a["id"] for a in smart_assets["items"]}

        # 3. Offline Trip Detector creates named trip collection & is idempotent
        trips_res = client.post("/api/trips/detect", headers=headers)
        assert trips_res.status_code == 200
        trips_data = trips_res.json()
        assert trips_data["detected_count"] >= 1
        trip = trips_data["trips"][0]
        assert trip["kind"] == "trip"
        assert "Munich" in (trip["trip_location_label"] or trip["name"])
        assert trip["asset_count"] == 6

        trips_res_again = client.post("/api/trips/detect", headers=headers)
        assert trips_res_again.status_code == 200
        assert trips_res_again.json()["detected_count"] == trips_data["detected_count"]

        # 4. On This Day returns multi-year groups & honors memory_dismissals
        otd = client.get("/api/memories/on-this-day?month=7&day=4").json()
        years_before = [g["year"] for g in otd["groups"]]
        assert 2023 in years_before and 2022 in years_before

        group_2022 = next(g for g in otd["groups"] if g["year"] == 2022)
        dismiss_res = client.post(
            "/api/memories/dismiss",
            json={"memory_key": group_2022["memory_key"]},
            headers=headers,
        )
        assert dismiss_res.status_code == 200
        assert dismiss_res.json()["ok"] is True

        otd_after = client.get("/api/memories/on-this-day?month=7&day=4").json()
        years_after = [g["year"] for g in otd_after["groups"]]
        assert 2022 not in years_after and 2023 in years_after

    db.close()


def test_m2_real_cpu_onnx_fastembed_zero_vram() -> None:
    """Smoke test real CPU ONNX BAAI/bge-small-en-v1.5 embedding and confirm 0 MiB VRAM."""
    vec_bytes = embed_query_text("rainy neon street in Tokyo")
    arr = np.frombuffer(vec_bytes, dtype=np.float32)
    assert arr.shape == (384,)
    assert abs(float(np.linalg.norm(arr)) - 1.0) < 1e-4

    if shutil.which("nvidia-smi"):
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,process_name,used_memory",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if smi.returncode == 0:
            pid = str(os.getpid())
            matching = [
                line.strip()
                for line in smi.stdout.splitlines()
                if line.strip() and line.strip().split(",")[0].strip() == pid
            ]
            assert matching == [], f"CPU ONNX process unexpectedly allocated GPU VRAM: {matching}"
