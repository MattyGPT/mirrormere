"""Sprint 2B End-to-End Integration & Verification Gates:
1. Video Intelligence: ffmpeg sprite + keyframes + mocked Whisper transcript -> exact
   matched_timestamp_sec from GET /api/search, 200 image/webp sprite, chmod -R a-w immutability.
2. Film LUTs + Local CPU Masking + Print Lab Exports: custom .cube upload, 0 MiB VRAM CPU
   subject mask (200 image/png), ParametricRecipe persistence, Blurb / Saal Digital / Artifact
   Uprising photo book exports with preflight_notes & read-only source immutability.
3. Ask Mirrormere: local multi-constraint curation query returning cited_assets + proposed
   Smart Collection + proposed Photo Book Draft (and 1-click materialization); cloud mode
   without approval_id blocked 403 and logged in append-only ai_usage_ledger; approved cloud
   ask executes cleanly with zero worker dead-letter errors.

Zero hardcoded user paths; all test artifacts live strictly inside pytest tmp_path.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import CloudJsonResponse
from mirrormere.worker.queue import run_worker_once

CUSTOM_WARM_CUBE = """\
TITLE "E2E Golden Film"
LUT_3D_SIZE 2
DOMAIN_MIN 0.0 0.0 0.0
DOMAIN_MAX 1.0 1.0 1.0
0.00 0.00 0.00
1.00 0.06 0.00
0.04 0.98 0.02
1.00 0.98 0.08
0.02 0.04 0.96
1.00 0.12 0.96
0.06 0.98 0.96
1.00 0.99 0.95
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(65_536):
            h.update(chunk)
    return h.hexdigest()


def _chmod_tree_ro(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            os.chmod(p, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        os.chmod(dirpath, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def _chmod_tree_rw(root: Path) -> None:
    for dirpath, _dirnames, _filenames in os.walk(root):
        os.chmod(dirpath, 0o755)
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            os.chmod(Path(dirpath) / fn, 0o644)


def _make_stack(
    tmp_path: Path,
    *,
    visual_image_embedder: Any = None,
    visual_query_embedder: Any = None,
    video_transcriber: Any = None,
    cloud_transport: Any = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 8 in res.applied_versions
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        visual_image_embedder=visual_image_embedder,
        visual_query_embedder=visual_query_embedder,
        video_transcriber=video_transcriber,
        cloud_transport=cloud_transport,
    )
    return app, cfg, db


def _build_synthetic_video(target: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None, "ffmpeg must be installed for Sprint 2B E2E video tests"
    target.parent.mkdir(parents=True, exist_ok=True)
    # 4-second synthetic MP4 with visual transitions + silent audio track
    cmd = [
        ffmpeg,
        "-nostdin",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=4:size=320x180:rate=10",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=16000:cl=mono",
        "-t",
        "4",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(target),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    assert proc.returncode == 0, f"ffmpeg failed: {proc.stderr}"
    assert target.is_file() and target.stat().st_size > 1024


def _build_portrait_photo(path: Path, *, width: int = 1200, height: int = 900) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), color=(55, 110, 175))
    draw = ImageDraw.Draw(img)
    # Warm lower horizon + distinct centered foreground subject for deterministic CPU masking
    draw.rectangle([0, height // 2, width, height], fill=(42, 78, 52))
    cx, cy = width // 2, height // 2
    draw.ellipse([cx - 220, cy - 240, cx + 220, cy + 280], fill=(225, 165, 118))
    draw.ellipse([cx - 90, cy - 90, cx - 30, cy - 30], fill=(35, 30, 28))
    draw.ellipse([cx + 30, cy - 90, cx + 90, cy - 30], fill=(35, 30, 28))
    img.save(path, format="JPEG", quality=92)


def _assert_zero_vram_cpu_ort() -> None:
    available = ort.get_available_providers()
    assert "CPUExecutionProvider" in available
    assert not any(
        ep in available
        for ep in ("CUDAExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider")
    ), f"Unexpected GPU ONNX provider installed: {available}"
    if shutil.which("nvidia-smi"):
        smi = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=False,
        )
        if smi.returncode == 0:
            my_pid = str(os.getpid())
            leaked = [
                line.strip()
                for line in smi.stdout.splitlines()
                if line.strip() and line.strip().split(",")[0].strip() == my_pid
            ]
            assert leaked == [], f"Unexpected GPU VRAM allocation by test process: {leaked}"


class _MockCloudAskTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[Any],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        assert images == [], "cloud_ask must send text+metadata only (zero raw image uploads)"
        self.calls.append({"model_id": model_id, "prompt": prompt})
        return CloudJsonResponse(
            data={"answer": "Found your sharpest Florence photos of Alice ready for a highlight book."},
            input_tokens=420,
            output_tokens=85,
            http_status=200,
        )


def test_s2b_e2e_gate1_video_intel_search_timestamp_sprite_and_readonly(tmp_path: Path) -> None:
    """Gate 1: ffmpeg sprite + keyframes + mocked Whisper -> exact matched_timestamp_sec, 200 WebP, a-w untouched."""
    lib_root = tmp_path / "readonly_video_lib"
    video_path = lib_root / "2026" / "birthday_toast.mp4"
    _build_synthetic_video(video_path)
    orig_sha = _sha256_file(video_path)
    orig_mtime = video_path.stat().st_mtime_ns

    def fake_keyframe_embedder(frame_path: Path) -> np.ndarray:
        vec = np.zeros(512, dtype=np.float32)
        idx = abs(hash(frame_path.name)) % 512
        vec[idx] = 1.0
        return vec

    def fake_transcriber(wav_path: Path) -> list[dict[str, Any]]:
        assert wav_path.is_file()
        return [
            {"start_sec": 0.2, "end_sec": 1.6, "text": "Lighting the candles now.", "language": "en"},
            {
                "start_sec": 2.4,
                "end_sec": 3.8,
                "text": "Happy birthday everyone! Make a wish!",
                "language": "en",
            },
        ]

    _chmod_tree_ro(lib_root)
    app, cfg, db = _make_stack(
        tmp_path,
        visual_image_embedder=fake_keyframe_embedder,
        video_transcriber=fake_transcriber,
    )
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            lib_resp = client.post(
                "/api/libraries",
                json={"name": "RO Videos", "root_path": str(lib_root)},
                headers=headers,
            )
            assert lib_resp.status_code == 201
            assert lib_resp.json()["is_read_only"] is True

            # Scan + metadata + thumbnails (lightweight lanes only)
            run_worker_once(db, cfg, lanes=("ui_urgent", "ingest_fast", "thumbs"), max_jobs=100)

            assets_resp = client.get("/api/assets")
            assert assets_resp.status_code == 200
            items = assets_resp.json()["items"]
            assert len(items) == 1
            vid_id = int(items[0]["id"])
            assert items[0]["media_type"] == "video"

            # CSRF check on analyze & transcribe
            assert client.post(f"/api/assets/{vid_id}/video/analyze").status_code == 403
            assert client.post(f"/api/assets/{vid_id}/video/transcribe").status_code == 403

            # Analyze video -> sprite + keyframes + vec_video_keyframes
            analyze_resp = client.post(f"/api/assets/{vid_id}/video/analyze", headers=headers)
            assert analyze_resp.status_code == 200
            analyze_data = analyze_resp.json()
            assert analyze_data["keyframes_count"] >= 2
            assert analyze_data["sprite_url"] == f"/media/video-sprite/{vid_id}"

            # Verify hover-scrub sprite WebP served with private Cache-Control
            sprite_resp = client.get(f"/media/video-sprite/{vid_id}")
            assert sprite_resp.status_code == 200
            assert sprite_resp.headers["content-type"] == "image/webp"
            assert "private" in sprite_resp.headers.get("cache-control", "")
            assert "public" not in sprite_resp.headers.get("cache-control", "")
            assert sprite_resp.content[:4] == b"RIFF"
            assert sprite_resp.content[8:12] == b"WEBP"

            # Transcribe audio -> FTS5 indexed transcript segments
            tr_resp = client.post(f"/api/assets/{vid_id}/video/transcribe", headers=headers)
            assert tr_resp.status_code == 200
            tr_data = tr_resp.json()
            assert tr_data["segments_count"] == 2
            assert tr_data["transcript_segments"][1]["start_sec"] == pytest.approx(2.4)

            # Search spoken phrase -> returns exact matched_timestamp_sec & sprite metadata
            search_resp = client.get("/api/search", params={"q": "birthday", "mode": "hybrid"})
            assert search_resp.status_code == 200
            hits = search_resp.json()["items"]
            assert len(hits) == 1
            assert hits[0]["id"] == vid_id
            assert hits[0]["matched_timestamp_sec"] == pytest.approx(2.4, abs=0.05)
            assert hits[0]["video_sprite_url"] == f"/media/video-sprite/{vid_id}"
            assert hits[0]["video_sprite_meta"]["frame_count"] >= 2

            # Detail hydrates video_intelligence + keyframe thumbnail route returns 200 WebP
            detail = client.get(f"/api/assets/{vid_id}").json()
            vi = detail["video_intelligence"]
            assert vi is not None
            assert vi["sprite_url"] == f"/media/video-sprite/{vid_id}"
            assert len(vi["keyframes"]) >= 2
            assert len(vi["transcript_segments"]) == 2
            kf_resp = client.get(vi["keyframes"][0]["thumb_url"])
            assert kf_resp.status_code == 200
            assert kf_resp.headers["content-type"] == "image/webp"

        # Original read-only video untouched; zero extra files written in library
        assert _sha256_file(video_path) == orig_sha
        assert video_path.stat().st_mtime_ns == orig_mtime
        assert sorted(p.name for p in (lib_root / "2026").iterdir()) == ["birthday_toast.mp4"]
    finally:
        db.close()
        _chmod_tree_rw(lib_root)


def test_s2b_e2e_gate2_custom_cube_lut_cpu_mask_recipe_and_print_labs(tmp_path: Path) -> None:
    """Gate 2: Custom .cube LUT + 0 MiB VRAM CPU subject mask + ParametricRecipe + Blurb/Saal/AU book exports."""
    lib_root = tmp_path / "readonly_photo_lib"
    photo_path = lib_root / "2026" / "portrait_hero.jpg"
    _build_portrait_photo(photo_path, width=1200, height=900)
    orig_sha = _sha256_file(photo_path)
    orig_mtime = photo_path.stat().st_mtime_ns

    _chmod_tree_ro(lib_root)
    app, cfg, db = _make_stack(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            lib_resp = client.post(
                "/api/libraries",
                json={"name": "RO Studio", "root_path": str(lib_root)},
                headers=headers,
            )
            assert lib_resp.status_code == 201
            run_worker_once(db, cfg, lanes=("ui_urgent", "ingest_fast", "thumbs"), max_jobs=100)

            photo_id = int(client.get("/api/assets").json()["items"][0]["id"])

            # 1. Built-in Film LUTs + Custom multipart .cube upload
            luts_resp = client.get("/api/luts")
            assert luts_resp.status_code == 200
            builtin_ids = {item["id"] for item in luts_resp.json()["items"]}
            assert {
                "film_portra_subtle",
                "film_classic_chrome",
                "film_trix_bw",
                "film_cinestill_night",
            }.issubset(builtin_ids)

            upload_resp = client.post(
                "/api/luts/upload",
                files={"file": ("golden_film.cube", CUSTOM_WARM_CUBE.encode("utf-8"), "text/plain")},
                data={"name": "E2E Golden Film"},
                headers=headers,
            )
            assert upload_resp.status_code == 200
            custom_lut = upload_resp.json()
            assert custom_lut["is_builtin"] is False
            custom_lut_id = custom_lut["id"]

            # Malformed .cube rejected cleanly
            bad_lut = client.post(
                "/api/luts/upload",
                json={"name": "Broken", "cube_text": "LUT_3D_SIZE 4\nnot_numbers"},
                headers=headers,
            )
            assert bad_lut.status_code == 422

            # 2. Local CPU Subject Mask (0 MiB VRAM) + immutable 8-bit PNG alpha matte
            mask_resp = client.post(f"/api/assets/{photo_id}/masks/subject", headers=headers)
            assert mask_resp.status_code == 200
            mask_data = mask_resp.json()
            assert mask_data["asset_id"] == photo_id
            assert mask_data["mask_type"] == "subject"
            assert mask_data["mask_url"] == f"/media/mask/{photo_id}/subject"

            matte_resp = client.get(f"/media/mask/{photo_id}/subject")
            assert matte_resp.status_code == 200
            assert matte_resp.headers["content-type"] == "image/png"
            assert "private" in matte_resp.headers.get("cache-control", "")
            assert "public" not in matte_resp.headers.get("cache-control", "")
            with Image.open(BytesIO(matte_resp.content)) as matte_img:
                assert matte_img.mode == "L"
                assert matte_img.width > 0 and matte_img.height > 0

            _assert_zero_vram_cpu_ort()

            # 3. Save custom LUT + Selective Mask in ParametricRecipe
            recipe_payload = {
                "recipe": {
                    "exposure_ev": 0.2,
                    "contrast": 8.0,
                    "lut_id": custom_lut_id,
                    "lut_strength": 0.75,
                    "masks": [
                        {
                            "mask_type": "subject",
                            "feather": 6.0,
                            "invert": False,
                            "exposure_ev": 0.4,
                            "contrast": 12.0,
                            "temp_shift": 8.0,
                            "vibrance": 15.0,
                        }
                    ],
                },
                "note": "E2E Golden Film + Subject Pop",
            }
            save_edit = client.put(f"/api/assets/{photo_id}/edits", json=recipe_payload, headers=headers)
            assert save_edit.status_code == 200
            saved_recipe = save_edit.json()["recipe"]
            assert saved_recipe["lut_id"] == custom_lut_id
            assert saved_recipe["lut_strength"] == pytest.approx(0.75)
            assert len(saved_recipe["masks"]) == 1
            assert saved_recipe["masks"][0]["mask_type"] == "subject"

            detail = client.get(f"/api/assets/{photo_id}").json()
            assert len(detail["available_masks"]) == 1
            assert detail["active_edit_stack"]["recipe"]["lut_id"] == custom_lut_id

            # 4. Create Photo Book directly with asset_ids & export across Blurb, Saal Digital, Artifact Uprising
            book_resp = client.post(
                "/api/books",
                json={
                    "title": "Print Lab E2E Book",
                    "subtitle": "Golden Film Study",
                    "asset_ids": [photo_id],
                },
                headers=headers,
            )
            assert book_resp.status_code == 201
            book = book_resp.json()
            assert book["slot_count"] >= 1
            book_id = int(book["id"])

            for vendor in ("blurb", "saal_digital", "artifact_uprising"):
                exp_resp = client.post(
                    f"/api/books/{book_id}/export",
                    json={"format": "pdf", "vendor_profile": vendor},
                    headers=headers,
                )
                assert exp_resp.status_code == 200, f"Vendor {vendor} failed: {exp_resp.text}"
                exp_data = exp_resp.json()
                assert exp_data["vendor_profile"] == vendor
                assert exp_data["byte_size"] > 1000
                assert len(exp_data["preflight_notes"]) >= 1
                dl_resp = client.get(f"/api/books/{book_id}/exports/{exp_data['download_filename']}")
                assert dl_resp.status_code == 200
                assert len(dl_resp.content) == exp_data["byte_size"]

        # Read-only source photo strictly untouched
        assert _sha256_file(photo_path) == orig_sha
        assert photo_path.stat().st_mtime_ns == orig_mtime
    finally:
        db.close()
        _chmod_tree_rw(lib_root)


def test_s2b_e2e_gate3_ask_mirrormere_local_multi_constraint_and_cloud_guardrail(
    tmp_path: Path,
) -> None:
    """Gate 3: Local multi-constraint Ask -> cited assets + collection + book draft; Cloud blocked 403 + ledger."""
    lib_root = tmp_path / "ask_lib"
    p1 = lib_root / "2025" / "florence_alice_sharp_1.jpg"
    p2 = lib_root / "2025" / "florence_alice_sharp_2.jpg"
    p3 = lib_root / "2025" / "florence_alice_blink.jpg"
    for p in (p1, p2, p3):
        _build_portrait_photo(p, width=800, height=600)

    mock_transport = _MockCloudAskTransport()
    app, cfg, db = _make_stack(tmp_path, cloud_transport=mock_transport)
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Family', ?) RETURNING id",
                    (str(lib_root),),
                ).fetchone()["id"]
            )
            person_id = int(
                conn.execute(
                    "INSERT INTO people (display_name, sort_name) VALUES ('Alice', 'alice') RETURNING id"
                ).fetchone()["id"]
            )
            mc_id = faces_q.ensure_face_model_config(conn)
            face_emb = np.ones(512, dtype=np.float32)
            face_emb /= float(np.linalg.norm(face_emb))
            emb_blob = face_emb.tobytes()

            def _seed_photo(
                rel: str,
                sharpness: float,
                aesthetic: float,
                blinking: int,
                rating: int,
            ) -> int:
                fn = Path(rel).name
                aid = int(
                    conn.execute(
                        """
                        INSERT INTO assets (
                            library_id, rel_path, dir_path, filename, stem, ext,
                            media_type, mime_type, file_size, mtime_ns,
                            width, height, aspect_ratio,
                            captured_at_utc, captured_year, captured_month, captured_day,
                            rating, sharpness_score, aesthetic_score, user_caption
                        )
                        VALUES (?, ?, '2025', ?, ?, 'jpg',
                                'photo', 'image/jpeg', 64000, 1750000000000000000,
                                800, 600, 1.3333,
                                '2025-10-14T16:30:00.000Z', 2025, 10, 14,
                                ?, ?, ?, 'Autumn stroll in Florence')
                        RETURNING id
                        """,
                        (lib_id, rel, fn, Path(rel).stem, rating, sharpness, aesthetic),
                    ).fetchone()["id"]
                )
                conn.execute(
                    """
                    INSERT INTO asset_locations (asset_id, country_name, admin1_name, city_name, source, display_path)
                    VALUES (?, 'Italy', 'Tuscany', 'Florence', 'exif_gps', 'Italy > Tuscany > Florence')
                    """,
                    (aid,),
                )
                conn.execute(
                    """
                    INSERT INTO face_detections (
                        asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                        landmarks_5pt_json, embedding_f32, det_score, quality_score,
                        assignment_state, person_id, is_blinking
                    )
                    VALUES (?, ?, 0.3, 0.2, 0.3, 0.4, '[]', ?, 0.98, 0.95, 'user_confirmed', ?, ?)
                    """,
                    (aid, mc_id, emb_blob, person_id, blinking),
                )
                assets_q.sync_asset_search_doc(conn, aid)
                return aid

            sharp1 = _seed_photo("2025/florence_alice_sharp_1.jpg", 420.0, 8.9, 0, 5)
            sharp2 = _seed_photo("2025/florence_alice_sharp_2.jpg", 390.0, 8.4, 0, 4)
            blinker = _seed_photo("2025/florence_alice_blink.jpg", 250.0, 5.2, 1, 2)

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Local Ask Mirrormere multi-constraint query -> cited assets + proposed collection + book draft
            ask_resp = client.post(
                "/api/ask",
                json={
                    "question": (
                        "Show me the sharpest photos of Alice in Italy from 2025 without blinks, "
                        "save as a smart collection, and draft a photo book"
                    ),
                    "provider": "local",
                },
                headers=headers,
            )
            assert ask_resp.status_code == 200
            ask_data = ask_resp.json()
            assert ask_data["provider_used"].startswith("local:")
            assert ask_data["answer"].strip()
            cited_ids = [a["id"] for a in ask_data["cited_assets"]]
            assert sharp1 in cited_ids
            assert sharp2 in cited_ids
            assert blinker not in cited_ids
            assert ask_data["proposed_collection"] is not None
            assert ask_data["proposed_book"] is not None
            assert len(ask_data["proposed_book"]["asset_ids"]) >= 2

            # Materialize 1-click Smart Collection + 1-click Photo Book Draft (exact AskDrawer flow!)
            col_resp = client.post(
                "/api/collections",
                json={
                    "name": ask_data["proposed_collection"]["name"],
                    "kind": "smart",
                    "smart_query_json": ask_data["proposed_collection"]["smart_query"],
                },
                headers=headers,
            )
            assert col_resp.status_code == 201
            assert col_resp.json()["kind"] == "smart"

            draft_book = client.post(
                "/api/books",
                json={
                    "title": ask_data["proposed_book"]["title"],
                    "subtitle": ask_data["proposed_book"]["subtitle"],
                    "asset_ids": ask_data["proposed_book"]["asset_ids"],
                },
                headers=headers,
            )
            assert draft_book.status_code == 201
            assert draft_book.json()["slot_count"] == len(ask_data["proposed_book"]["asset_ids"])

            # 2. Cloud Ask WITHOUT approval_id -> strictly blocked 403 + logged in append-only ai_usage_ledger
            blocked_resp = client.post(
                "/api/ask",
                json={
                    "question": "Summarize my Florence trip",
                    "provider": "cloud",
                },
                headers=headers,
            )
            assert blocked_resp.status_code == 403
            assert len(mock_transport.calls) == 0

            with db.read_conn() as rconn:
                ledger_rows = rconn.execute(
                    """
                    SELECT id, operation_type, status
                    FROM ai_usage_ledger
                    WHERE operation_type = 'cloud_ask'
                    ORDER BY id ASC
                    """
                ).fetchall()
                assert len(ledger_rows) == 1
                assert ledger_rows[0]["status"] == "blocked_unapproved"
                blocked_ledger_id = int(ledger_rows[0]["id"])

            # Confirm ai_usage_ledger remains strictly append-only (UPDATE/DELETE aborted)
            with pytest.raises(sqlite3.IntegrityError), db.write_tx() as wconn:
                wconn.execute(
                    "UPDATE ai_usage_ledger SET status = 'succeeded' WHERE id = ?",
                    (blocked_ledger_id,),
                )
            with pytest.raises(sqlite3.IntegrityError), db.write_tx() as wconn:
                wconn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (blocked_ledger_id,))

            # 3. Full Cloud Ask approval -> POST /api/ask succeeds + worker cloud_optin doesn't dead-letter
            set_secret(GEMINI_API_KEY_NAME, "test-s2b-e2e-key", data_dir=cfg.data_dir, use_keyring=False)
            approve_resp = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_ask",
                    "asset_ids": [],
                    "instruction": "Summarize my Florence trip",
                    "user_confirmed": True,
                },
                headers=headers,
            )
            assert approve_resp.status_code == 200
            approval_id = int(approve_resp.json()["approval_id"])

            # Even if worker claims the cloud_optin job before POST /api/ask runs, it must succeed as a no-op
            run_worker_once(db, cfg, lanes=("cloud_optin",), max_jobs=10)
            with db.read_conn() as rconn:
                dead_cnt = int(
                    rconn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE job_type = 'cloud_ask' AND status = 'dead_letter'"
                    ).fetchone()[0]
                )
                assert dead_cnt == 0

            approved_ask = client.post(
                "/api/ask",
                json={
                    "question": "Summarize my Florence trip",
                    "provider": "cloud",
                    "approval_id": approval_id,
                },
                headers=headers,
            )
            assert approved_ask.status_code == 200
            assert approved_ask.json()["provider_used"].startswith("cloud:")
            assert len(mock_transport.calls) == 1
    finally:
        db.close()
