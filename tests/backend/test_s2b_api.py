"""Sprint 2B Wave 2 REST API tests: LUTs, Print Labs, Masks, Video Intel, Ask & Settings."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import video_intel as video_intel_q

VALID_2X2X2_CUBE = """\
TITLE "Test Warm Look"
LUT_3D_SIZE 2
DOMAIN_MIN 0.0 0.0 0.0
DOMAIN_MAX 1.0 1.0 1.0
0.00 0.00 0.00
1.00 0.05 0.00
0.05 1.00 0.00
1.00 1.00 0.05
0.00 0.05 1.00
1.00 0.10 1.00
0.05 1.00 1.00
1.00 1.00 1.00
"""

MALFORMED_CUBE = """\
TITLE "Broken LUT"
LUT_3D_SIZE 4
0.0 0.0 0.0
not_a_float 0.5 0.5
"""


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
    visual_image_embedder: Callable[[Any], Any] | None = None,
    video_transcriber: Any | None = None,
    mask_engine: Any | None = None,
    cloud_transport: Any | None = None,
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
        visual_image_embedder=visual_image_embedder,
        video_transcriber=video_transcriber,
        mask_engine=mask_engine,
        cloud_transport=cloud_transport,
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
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    width: int = 1600,
    height: int = 1200,
    duration_ms: int | None = None,
    captured_at_utc: str = "2026-06-15T12:00:00.000Z",
    year: int = 2026,
    month: int = 6,
    day: int = 15,
    rating: int = 0,
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")
    aspect = round(width / height, 4) if height > 0 else 1.0
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, duration_ms,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, user_caption
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 120000, 1750000000000000000,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                width,
                height,
                aspect,
                duration_ms,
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


def _create_sample_photo(path: Path, width: int = 640, height: int = 480) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Sky top band + warm center subject for deterministic CPU masking & book rendering
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    arr[: height // 3, :, :] = (90, 150, 230)
    arr[height // 3 :, :, :] = (45, 75, 55)
    arr[height // 3 : (2 * height) // 3, width // 3 : (2 * width) // 3, :] = (210, 140, 100)
    Image.fromarray(arr, mode="RGB").save(path, format="JPEG", quality=92)


def _create_synthetic_mp4(path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not installed in test environment")
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=2:size=320x180:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        # Fallback to mpeg4 if libx264 isn't compiled in
        cmd_fallback = [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=320x180:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ]
        subprocess.run(cmd_fallback, capture_output=True, text=True, check=True)


def test_luts_list_upload_and_malformed_cube_422(tmp_path: Path) -> None:
    """Verify GET /api/luts, POST /api/luts/upload (JSON + multipart + CSRF + malformed 422)."""
    app, _, db = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            r_list = client.get("/api/luts")
            assert r_list.status_code == 200
            items = r_list.json()["items"]
            ids = {it["id"] for it in items}
            assert "film_portra_subtle" in ids
            assert "film_classic_chrome" in ids
            assert "film_trix_bw" in ids
            assert "film_cinestill_night" in ids
            assert all(len(it["preview_swatches"]) >= 1 for it in items)

            # CSRF enforced on POST /api/luts/upload
            r_no_csrf = client.post(
                "/api/luts/upload",
                json={"name": "No CSRF", "cube_text": VALID_2X2X2_CUBE},
            )
            assert r_no_csrf.status_code == 403

            # Valid JSON upload
            r_json = client.post(
                "/api/luts/upload",
                headers={CSRF_HEADER: csrf},
                json={"name": "Tokyo Warm", "cube_text": VALID_2X2X2_CUBE},
            )
            assert r_json.status_code == 200
            uploaded_json = r_json.json()
            assert uploaded_json["name"] == "Tokyo Warm"
            assert uploaded_json["is_builtin"] is False

            # Valid multipart file upload
            r_multi = client.post(
                "/api/luts/upload",
                headers={CSRF_HEADER: csrf},
                files={"file": ("alpine_slide.cube", VALID_2X2X2_CUBE.encode("utf-8"), "text/plain")},
                data={"name": "Alpine Slide"},
            )
            assert r_multi.status_code == 200
            uploaded_multi = r_multi.json()
            assert uploaded_multi["name"] == "Alpine Slide"
            assert uploaded_multi["is_builtin"] is False

            # Both uploaded LUTs appear in GET /api/luts
            r_list2 = client.get("/api/luts")
            assert r_list2.status_code == 200
            new_ids = {it["id"] for it in r_list2.json()["items"]}
            assert uploaded_json["id"] in new_ids
            assert uploaded_multi["id"] in new_ids

            # Malformed .cube rejected with 422 (both JSON and multipart)
            r_bad_json = client.post(
                "/api/luts/upload",
                headers={CSRF_HEADER: csrf},
                json={"name": "Broken Look", "cube_text": MALFORMED_CUBE},
            )
            assert r_bad_json.status_code == 422

            r_bad_multi = client.post(
                "/api/luts/upload",
                headers={CSRF_HEADER: csrf},
                files={"file": ("broken.cube", MALFORMED_CUBE.encode("utf-8"), "text/plain")},
            )
            assert r_bad_multi.status_code == 422
    finally:
        db.close()


def test_book_export_with_blurb_vendor_profile(tmp_path: Path) -> None:
    """Verify POST /api/books/{id}/export passes vendor_profile='blurb' and returns preflight_notes."""
    app, _, db = _make_app(tmp_path)
    try:
        lib_dir = tmp_path / "photos"
        lib_id = _insert_library(db, lib_dir)
        img_rel = "2026/book_cover.jpg"
        _create_sample_photo(lib_dir / img_rel, width=1600, height=1200)
        asset_id = _insert_asset(db, lib_id, rel_path=img_rel, width=1600, height=1200)

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            r_create = client.post(
                "/api/books",
                headers={CSRF_HEADER: csrf},
                json={"title": "Blurb Test Book", "subtitle": "Autumn 2026"},
            )
            assert r_create.status_code == 201
            book = r_create.json()
            book_id = book["id"]

            r_spread = client.post(
                f"/api/books/{book_id}/spreads",
                headers={CSRF_HEADER: csrf},
                json={"template": "1up_full_bleed", "chapter_title": "Chapter 1"},
            )
            assert r_spread.status_code == 200
            spread_id = r_spread.json()["spreads"][0]["id"]

            r_slot = client.put(
                f"/api/books/{book_id}/spreads/{spread_id}/slots",
                headers={CSRF_HEADER: csrf},
                json={"slot_index": 0, "asset_id": asset_id},
            )
            assert r_slot.status_code == 200

            # CSRF enforced on export
            r_no_csrf = client.post(
                f"/api/books/{book_id}/export",
                json={"format": "pdf", "vendor_profile": "blurb"},
            )
            assert r_no_csrf.status_code == 403

            r_export = client.post(
                f"/api/books/{book_id}/export",
                headers={CSRF_HEADER: csrf},
                json={"format": "pdf", "vendor_profile": "blurb"},
            )
            assert r_export.status_code == 200
            exported = r_export.json()
            assert exported["book_id"] == book_id
            assert exported["vendor_profile"] == "blurb"
            assert isinstance(exported["preflight_notes"], list)
            assert len(exported["preflight_notes"]) >= 1
            assert exported["byte_size"] > 0

            r_dl = client.get(f"/api/books/{book_id}/exports/{exported['download_filename']}")
            assert r_dl.status_code == 200
            assert len(r_dl.content) == exported["byte_size"]
    finally:
        db.close()


def test_local_ai_mask_post_and_media_serving_and_anti_traversal(tmp_path: Path) -> None:
    """Verify POST /api/assets/{id}/masks/subject, GET /media/mask/{id}/subject, and anti-traversal."""
    app, _, db = _make_app(tmp_path)
    try:
        lib_dir = tmp_path / "mask_lib"
        lib_id = _insert_library(db, lib_dir)
        img_rel = "2026/portrait.jpg"
        _create_sample_photo(lib_dir / img_rel, width=320, height=240)
        asset_id = _insert_asset(db, lib_id, rel_path=img_rel, width=320, height=240)

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # CSRF check
            assert client.post(f"/api/assets/{asset_id}/masks/subject").status_code == 403

            # Missing asset -> 404; invalid mask_type -> 422
            assert (
                client.post(
                    "/api/assets/999999/masks/subject",
                    headers={CSRF_HEADER: csrf},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/assets/{asset_id}/masks/not_a_mask",
                    headers={CSRF_HEADER: csrf},
                ).status_code
                == 422
            )

            # Generate subject mask
            r_gen = client.post(
                f"/api/assets/{asset_id}/masks/subject",
                headers={CSRF_HEADER: csrf},
            )
            assert r_gen.status_code == 200
            mask_out = r_gen.json()
            assert mask_out["asset_id"] == asset_id
            assert mask_out["mask_type"] == "subject"
            assert mask_out["mask_url"] == f"/media/mask/{asset_id}/subject"
            assert mask_out["width"] > 0
            assert mask_out["height"] > 0

            # Fetch generated 8-bit PNG alpha matte
            r_media = client.get(f"/media/mask/{asset_id}/subject")
            assert r_media.status_code == 200
            assert r_media.headers["content-type"].startswith("image/png")
            assert "private" in r_media.headers.get("cache-control", "")
            assert "public" not in r_media.headers.get("cache-control", "")
            img = Image.open(BytesIO(r_media.content))
            assert img.format == "PNG"
            assert img.mode in ("L", "1", "RGBA")

            # Strict anti-traversal guard on /media/mask/{id}/{mask_type}
            with db.write_tx() as conn:
                conn.execute(
                    """
                    INSERT INTO asset_masks (
                        asset_id, mask_type, rel_path, width, height, engine, created_at
                    )
                    VALUES (?, 'sky', '../../etc/passwd', 10, 10, 'test', '2026-06-15T12:00:00.000Z')
                    """,
                    (asset_id,),
                )
            r_trav = client.get(f"/media/mask/{asset_id}/sky")
            assert r_trav.status_code == 403
    finally:
        db.close()


def test_video_analyze_sprite_keyframe_media_and_transcribe(tmp_path: Path) -> None:
    """Verify video analyze, immutable sprite/keyframe media, anti-traversal, and transcribe."""
    def fake_image_embedder(_img: Any) -> bytes:
        vec = np.zeros(512, dtype=np.float32)
        vec[3] = 1.0
        return vec.tobytes()

    def fake_transcriber(_wav_path: Path) -> list[dict[str, Any]]:
        return [
            {
                "start_sec": 0.2,
                "end_sec": 1.1,
                "text": "Happy birthday from Kyoto station",
                "language": "en",
            },
            {
                "start_sec": 1.2,
                "end_sec": 1.9,
                "text": "Make a wish now",
                "language": "en",
            },
        ]

    app, _, db = _make_app(
        tmp_path,
        visual_image_embedder=fake_image_embedder,
        video_transcriber=fake_transcriber,
    )
    try:
        lib_dir = tmp_path / "video_lib"
        lib_id = _insert_library(db, lib_dir)

        photo_rel = "2026/still.jpg"
        _create_sample_photo(lib_dir / photo_rel, width=320, height=240)
        photo_id = _insert_asset(db, lib_id, rel_path=photo_rel, media_type="photo")

        video_rel = "2026/clip.mp4"
        _create_synthetic_mp4(lib_dir / video_rel)
        video_id = _insert_asset(
            db,
            lib_id,
            rel_path=video_rel,
            media_type="video",
            mime_type="video/mp4",
            width=320,
            height=180,
            duration_ms=2000,
        )

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # CSRF check
            assert client.post(f"/api/assets/{video_id}/video/analyze").status_code == 403
            assert client.post(f"/api/assets/{video_id}/video/transcribe").status_code == 403

            # 404 on missing asset; 400 on non-video photo
            assert (
                client.post(
                    "/api/assets/999999/video/analyze",
                    headers={CSRF_HEADER: csrf},
                ).status_code
                == 404
            )
            assert (
                client.post(
                    f"/api/assets/{photo_id}/video/analyze",
                    headers={CSRF_HEADER: csrf},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    f"/api/assets/{photo_id}/video/transcribe",
                    headers={CSRF_HEADER: csrf},
                ).status_code
                == 400
            )

            # Analyze video -> sprite + keyframes
            r_analyze = client.post(
                f"/api/assets/{video_id}/video/analyze",
                headers={CSRF_HEADER: csrf},
            )
            assert r_analyze.status_code == 200
            analyze_body = r_analyze.json()
            assert analyze_body["keyframes_count"] >= 1
            assert analyze_body["sprite_url"] is not None

            # Fetch private WebP sprite via both canonical hyphenated path and DB URL
            r_sprite = client.get(f"/media/video-sprite/{video_id}")
            assert r_sprite.status_code == 200
            assert r_sprite.headers["content-type"].startswith("image/webp")
            assert "private" in r_sprite.headers.get("cache-control", "")
            assert Image.open(BytesIO(r_sprite.content)).format == "WEBP"

            r_sprite_alias = client.get(f"/media/video_sprite/{video_id}")
            assert r_sprite_alias.status_code == 200

            # Fetch private WebP keyframe thumbnail
            with db.read_conn() as conn:
                intel = video_intel_q.get_video_intelligence(conn, video_id)
            assert len(intel.keyframes) >= 1
            kf_id = intel.keyframes[0].id
            r_kf = client.get(f"/media/video-keyframe/{kf_id}")
            assert r_kf.status_code == 200
            assert r_kf.headers["content-type"].startswith("image/webp")
            assert "private" in r_kf.headers.get("cache-control", "")

            # Transcribe video -> segments persisted + searchable with matched_timestamp_sec
            r_tr = client.post(
                f"/api/assets/{video_id}/video/transcribe",
                headers={CSRF_HEADER: csrf},
            )
            assert r_tr.status_code == 200
            tr_body = r_tr.json()
            assert tr_body["segments_count"] == 2
            assert tr_body["transcript_segments"][0]["text"] == "Happy birthday from Kyoto station"
            assert tr_body["transcript_segments"][0]["start_sec"] == pytest.approx(0.2)

            r_search = client.get("/api/search", params={"q": "Kyoto station", "mode": "keyword"})
            assert r_search.status_code == 200
            hits = r_search.json()["items"]
            assert [h["id"] for h in hits] == [video_id]
            assert hits[0]["matched_timestamp_sec"] == pytest.approx(0.2)

            # Anti-traversal check on /media/video-sprite/{id}
            with db.write_tx() as conn:
                conn.execute(
                    "UPDATE assets SET video_sprite_rel_path = '../secret.webp' WHERE id = ?",
                    (video_id,),
                )
            assert client.get(f"/media/video-sprite/{video_id}").status_code == 403
    finally:
        db.close()


def test_ask_mirrormere_local_cloud_blocked_csrf_and_settings_roundtrip(tmp_path: Path) -> None:
    """Verify POST /api/ask local & cloud refusal (403), CSRF, and Sprint 2B settings round-trip."""
    app, _, db = _make_app(tmp_path)
    try:
        lib_dir = tmp_path / "ask_lib"
        lib_id = _insert_library(db, lib_dir)
        a1 = _insert_asset(
            db,
            lib_id,
            rel_path="2025/kyoto_temple.jpg",
            captured_at_utc="2025-11-10T09:00:00Z",
            year=2025,
            month=11,
            day=10,
            rating=5,
            user_caption="Golden autumn temple in Kyoto",
        )
        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                VALUES (?, 'JP', 'Japan', 'Kyoto', 'Japan / Kyoto', 'exif_gps')
                """,
                (a1,),
            )
            assets_q.sync_asset_search_doc(conn, a1)

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]

            # 1. Sprint 2B settings round-trip
            r_s0 = client.get("/api/settings")
            assert r_s0.status_code == 200
            s0 = r_s0.json()["settings"]
            assert s0["audio_transcription_enabled"] == "false"
            assert s0["whisper_model"] == "large-v3-turbo"

            r_sp = client.patch(
                "/api/settings",
                headers={CSRF_HEADER: csrf},
                json={
                    "updates": {
                        "audio_transcription_enabled": "true",
                        "whisper_model": "base.en",
                    }
                },
            )
            assert r_sp.status_code == 200
            assert r_sp.json()["settings"]["audio_transcription_enabled"] == "true"
            assert r_sp.json()["settings"]["whisper_model"] == "base.en"

            r_s1 = client.get("/api/settings")
            assert r_s1.status_code == 200
            assert r_s1.json()["settings"]["audio_transcription_enabled"] == "true"
            assert r_s1.json()["settings"]["whisper_model"] == "base.en"

            # 2. CSRF enforced on POST /api/ask
            r_no_csrf = client.post(
                "/api/ask",
                json={"question": "Show my Kyoto photos", "provider": "local"},
            )
            assert r_no_csrf.status_code == 403

            # 3. Local mode works cleanly offline without llama-server
            r_local = client.post(
                "/api/ask",
                headers={CSRF_HEADER: csrf},
                json={
                    "question": "Find my best photos from Kyoto and make a book",
                    "provider": "local",
                },
            )
            assert r_local.status_code == 200
            local_body = r_local.json()
            assert isinstance(local_body["answer"], str) and len(local_body["answer"]) > 0
            assert local_body["provider_used"]
            assert any(c["id"] == a1 for c in local_body["cited_assets"])
            assert isinstance(local_body["tool_calls_summary"], list)

            # 4. Cloud mode without approval_id is hard-blocked with 403
            r_cloud_blocked = client.post(
                "/api/ask",
                headers={CSRF_HEADER: csrf},
                json={
                    "question": "Summarize my Kyoto trip",
                    "provider": "cloud",
                },
            )
            assert r_cloud_blocked.status_code == 403
    finally:
        db.close()
