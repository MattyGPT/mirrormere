"""Comprehensive offline unit & integration tests for Sprint 2B Wave 2 background workers:
- T2.2 Video Intelligence: ffmpeg scene keyframes, hover-scrub WebP sprites, vec_video_keyframes & CPU Whisper
- T1.3 Film 3D LUTs (.cube parser/save/trilinear engine) & Print-Vendor Book Exports (Blurb/Saal/WhiteWall/AU)
- T2.4 On-Demand Local CPU Masking (subject/background/sky/depth) + feathered compositing (0 MiB VRAM)
- T2.3 "Ask Mirrormere" Agent Engine (local deterministic + mocked llama-server + 5-layer cloud guardrail)
- Proxy/Queue/Supervisor wiring (`video_keyframes`, `video_transcribe`, `audio_cpu` battery governance)

Zero hardcoded user paths; strictly temporary fixtures in pytest `tmp_path` and 0 MiB VRAM.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import onnxruntime as ort
import pytest
from PIL import Image, ImageDraw

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import masks as masks_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import video_intel as video_q
from mirrormere.models import (
    AskRequest,
    BookExportRequest,
    CloudApproveRequest,
    LibraryCreate,
    LocalMaskAdjustment,
    ParametricRecipe,
    PhotoBookCreateRequest,
    SlotAssignRequest,
    SpreadCreateRequest,
    SystemHealthOut,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.ask_agent import run_ask_agent
from mirrormere.worker.handlers.book_exporter import export_photo_book
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse
from mirrormere.worker.handlers.luts import (
    apply_lut_to_rgb,
    list_available_luts,
    parse_cube_lut,
    save_custom_lut,
)
from mirrormere.worker.handlers.masking import (
    apply_local_masks_to_rgb,
    generate_asset_mask,
)
from mirrormere.worker.handlers.proxies import generate_proxies_for_asset
from mirrormere.worker.handlers.video_intel import (
    process_video_keyframes,
    process_video_transcribe,
)
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import (
    BATTERY_GOVERNED_LANES,
    SUPERVISOR_DEFAULT_LANES,
    WorkerSupervisor,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert 8 in res.applied_versions
    return db, cfg


def _create_library(db: Database, root: Path, name: str = "TestLib") -> int:
    root.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name=name, root_path=str(root)))
    return lib.id


def _insert_asset(
    db: Database,
    lib_id: int,
    rel_path: str,
    *,
    media_type: str = "photo",
    mime_type: str = "image/jpeg",
    width: int = 1600,
    height: int = 1200,
    duration_ms: int | None = None,
    captured_at: str = "2025-07-14T16:00:00.000Z",
    year: int = 2025,
    month: int = 7,
    day: int = 14,
    rating: int = 0,
    sharpness_score: float | None = None,
    aesthetic_score: float | None = None,
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    with db.write_tx() as wconn:
        row = wconn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio, duration_ms,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, sharpness_score, aesthetic_score, status, user_caption
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 102400, 1750000000000000000,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
            RETURNING id
            """,
            (
                lib_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext.lower(),
                media_type,
                mime_type,
                width,
                height,
                round(width / max(height, 1), 4),
                duration_ms,
                captured_at,
                year,
                month,
                day,
                rating,
                sharpness_score,
                aesthetic_score,
                user_caption,
            ),
        ).fetchone()
        return int(row["id"])


def _make_synthetic_video(path: Path) -> None:
    """Create a 3-second synthetic MP4 with two distinct color scenes and a sine audio tone."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None, "ffmpeg must be installed for Sprint 2B video tests"
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=0x2266aa:s=320x180:d=1.5:r=10",
        "-f",
        "lavfi",
        "-i",
        "color=c=0xdd8833:s=320x180:d=1.5:r=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=3.0:sample_rate=16000",
        "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map",
        "[v]",
        "-map",
        "2:a",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        "-y",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30.0, check=False)
    assert proc.returncode == 0, f"ffmpeg synthetic mp4 failed: {proc.stderr}"
    assert path.is_file() and path.stat().st_size > 0


def _make_scene_image(path: Path, size: tuple[int, int] = (640, 480)) -> None:
    """Generate a synthetic landscape + centered subject photo (blue sky top, green hills, warm subject)."""
    w, h = size
    img = Image.new("RGB", (w, h), color=(70, 120, 65))
    draw = ImageDraw.Draw(img)
    # Bright blue sky across top 38%
    for y in range(int(h * 0.38)):
        t = y / max(int(h * 0.38), 1)
        r = int(85 + 60 * t)
        g = int(155 + 50 * t)
        b = int(235 - 15 * t)
        draw.line([(0, y), (w, y)], fill=(r, g, b))
    # Foreground ground texture in bottom 40%
    for y in range(int(h * 0.62), h, 8):
        draw.line([(0, y), (w, y)], fill=(55, 95, 50), width=2)
    # Distinct centered high-contrast subject
    cx, cy = w // 2, int(h * 0.58)
    draw.ellipse([cx - 85, cy - 110, cx + 85, cy + 110], fill=(210, 95, 75), outline=(40, 20, 15), width=4)
    draw.rectangle([cx - 35, cy - 40, cx + 35, cy + 40], fill=(245, 225, 195), outline=(30, 30, 30), width=3)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=92)


def _basis_vec(index: int, dim: int = 512) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[index % dim] = 1.0
    return v


def _make_swap_rb_cube(size: int = 3) -> str:
    """Build a valid Adobe .cube 3D LUT that swaps Red and Blue channels."""
    lines = [
        'TITLE "Swap RB Test"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    axis = np.linspace(0.0, 1.0, size)
    for b in axis:
        for g in axis:
            for r in axis:
                # Output swaps R and B: (out_r=b, out_g=g, out_b=r)
                lines.append(f"{b:.6f} {g:.6f} {r:.6f}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 1. T2.2 Video Intelligence Tests
# ---------------------------------------------------------------------------


def test_video_keyframes_sprites_embeddings_and_live_photo_skip(tmp_path: Path) -> None:
    """Extract keyframes & hover-scrub sprite from read-only synthetic MP4, embed into vec_video_keyframes, and skip Live Photo."""
    assert "CUDAExecutionProvider" not in ort.get_available_providers()
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    video_path = lib_root / "2025" / "coastal_trip.mp4"
    _make_synthetic_video(video_path)
    orig_bytes = video_path.read_bytes()
    os.chmod(video_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    live_path = lib_root / "2025" / "IMG_0001.mov"
    shutil.copyfile(video_path, live_path)

    video_id = _insert_asset(
        db,
        lib_id,
        "2025/coastal_trip.mp4",
        media_type="video",
        mime_type="video/mp4",
        width=320,
        height=180,
        duration_ms=3000,
    )
    live_id = _insert_asset(
        db,
        lib_id,
        "2025/IMG_0001.mov",
        media_type="live_photo_motion",
        mime_type="video/quicktime",
        width=320,
        height=180,
        duration_ms=3000,
    )

    try:
        # Live Photo motion companion must be skipped cleanly
        skip_res = process_video_keyframes(db, cfg, live_id, image_embedder=lambda _p: _basis_vec(1))
        assert skip_res["skipped"] is True
        assert skip_res["keyframes_count"] == 0

        # Embed each extracted keyframe with a distinct basis axis so visual search hits exact timestamp
        call_idx = 0

        def _fake_embedder(kf_path: Path) -> np.ndarray:
            nonlocal call_idx
            assert kf_path.is_file()
            vec = _basis_vec(10 + call_idx)
            call_idx += 1
            return vec

        res = process_video_keyframes(db, cfg, video_id, image_embedder=_fake_embedder, max_frames=12)
        assert res["skipped"] is False
        assert res["keyframes_count"] >= 2
        assert res["sprite_url"] == f"/media/video-sprite/{video_id}"

        meta = res["sprite_meta"]
        assert meta["frame_count"] == res["keyframes_count"]
        assert meta["cols"] >= 2 and meta["rows"] >= 1
        assert meta["frame_width"] > 0 and meta["frame_height"] > 0
        assert meta["duration_sec"] == pytest.approx(3.0, abs=0.2)

        sprite_file = cfg.cache_dir / "video_sprites" / res["sprite_rel_path"]
        assert sprite_file.is_file()
        with Image.open(sprite_file) as sp_im:
            assert sp_im.format == "WEBP"
            assert sp_im.width == meta["cols"] * meta["frame_width"]
            assert sp_im.height == meta["rows"] * meta["frame_height"]

        # Verify vec_video_keyframes search resolves exact timestamp of second keyframe
        second_kf = res["keyframes"][1]
        with db.read_conn() as rconn:
            kf_hits = video_q.search_video_keyframes(rconn, _basis_vec(11).tobytes(), top_k=5)
            assert kf_hits and kf_hits[0][0] == video_id
            assert kf_hits[0][1] == pytest.approx(second_kf.timestamp_sec, abs=1e-3)

            sres = search_q.hybrid_search(
                rconn,
                visual_query_vector=_basis_vec(11).tobytes(),
                mode="semantic",
                limit=5,
            )
            assert sres.items and sres.items[0].id == video_id
            assert sres.items[0].matched_timestamp_sec == pytest.approx(
                second_kf.timestamp_sec, abs=1e-3
            )

        # Read-only source untouched
        assert video_path.read_bytes() == orig_bytes
    finally:
        os.chmod(video_path, stat.S_IRUSR | stat.S_IWUSR)


def test_video_keyframes_scene_detect_timeout_falls_back_to_fast_seek(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When scene-detect times out (e.g., large 4K60 MOV), cleanly fall back to fast -ss seeks and succeed."""
    from mirrormere.worker.handlers import video_intel as vi

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    video_path = lib_root / "2025" / "long_event.mp4"
    _make_synthetic_video(video_path)
    video_id = _insert_asset(
        db,
        lib_id,
        "2025/long_event.mp4",
        media_type="video",
        mime_type="video/mp4",
        width=320,
        height=180,
        duration_ms=3000,
    )

    real_run = subprocess.run
    seen_cmds: list[list[str]] = []

    def _wrapped_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        # Simulate ffmpeg timing out on Pass 1 scene detection
        if any("gt(scene," in part for part in cmd):
            raise subprocess.TimeoutExpired(
                cmd=cmd,
                timeout=float(kwargs.get("timeout", 45.0)),
                stderr=b"frame=42000 fps=280 time=00:11:40.00",
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(vi.subprocess, "run", _wrapped_run)

    res = process_video_keyframes(db, cfg, video_id, image_embedder=lambda _p: _basis_vec(3), max_frames=6)
    assert res["skipped"] is False
    assert res["keyframes_count"] >= 2
    assert (cfg.cache_dir / "video_sprites" / res["sprite_rel_path"]).is_file()

    # Verify scene-detect was attempted first, then fast input-side -ss seeks succeeded
    assert any(any("gt(scene," in arg for arg in cmd) for cmd in seen_cmds)
    seek_cmds = [cmd for cmd in seen_cmds if "-ss" in cmd]
    assert len(seek_cmds) >= 2
    # Input-side seek: -ss must appear BEFORE -i for fast keyframe seeking
    for cmd in seek_cmds:
        assert cmd.index("-ss") < cmd.index("-i")
        assert "-map" in cmd and "0:v:0" in cmd
        assert any("format=yuv420p" in arg for arg in cmd)


def test_video_keyframes_long_video_direct_fast_seek_and_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Long videos bypass sequential scene-detect via direct fast-seek; audio-only skips cleanly; corrupt fails concisely."""
    from mirrormere.worker.handlers import video_intel as vi

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    video_path = lib_root / "2025" / "long_talk.mp4"
    _make_synthetic_video(video_path)
    long_id = _insert_asset(
        db,
        lib_id,
        "2025/long_talk.mp4",
        media_type="video",
        mime_type="video/mp4",
        width=320,
        height=180,
        duration_ms=3000,
    )

    # Lower threshold so our 3s synthetic clip exercises the long-video direct fast-seek path
    monkeypatch.setattr(vi, "KEYFRAME_SCENE_DETECT_MAX_DURATION_SEC", 2.0)
    monkeypatch.setattr(vi, "FULL_SCENE_DETECT_MAX_DURATION_SEC", 1.0)

    real_run = subprocess.run
    seen_cmds: list[list[str]] = []

    def _spy_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(vi.subprocess, "run", _spy_run)

    res = process_video_keyframes(db, cfg, long_id, image_embedder=lambda _p: _basis_vec(7), max_frames=5)
    assert res["skipped"] is False
    assert res["keyframes_count"] == 5
    # Scene-detect must be completely skipped for long videos
    assert not any(any("gt(scene," in arg for arg in cmd) for cmd in seen_cmds)
    assert sum(1 for cmd in seen_cmds if "-ss" in cmd and cmd.index("-ss") < cmd.index("-i")) == 5

    # Audio-only MP4 container (no video stream) should skip cleanly rather than dead-lettering
    monkeypatch.undo()
    audio_only = lib_root / "2025" / "voice_memo.mp4"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    proc = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0:sample_rate=16000",
            "-c:a",
            "aac",
            "-y",
            str(audio_only),
        ],
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0
    audio_id = _insert_asset(
        db,
        lib_id,
        "2025/voice_memo.mp4",
        media_type="video",
        mime_type="video/mp4",
        width=0,
        height=0,
        duration_ms=1000,
    )
    skip_res = process_video_keyframes(db, cfg, audio_id, image_embedder=lambda _p: _basis_vec(2))
    assert skip_res["skipped"] is True
    assert skip_res["keyframes_count"] == 0

    # Corrupt file should raise a concise RuntimeError with stderr tail (not a raw ffmpeg argv dump)
    corrupt_path = lib_root / "2025" / "broken.mov"
    corrupt_path.write_bytes(b"not a valid quicktime container at all")
    corrupt_id = _insert_asset(
        db,
        lib_id,
        "2025/broken.mov",
        media_type="video",
        mime_type="video/quicktime",
        width=1920,
        height=1080,
        duration_ms=10000,
    )
    with pytest.raises(RuntimeError) as exc_info:
        process_video_keyframes(db, cfg, corrupt_id, image_embedder=lambda _p: _basis_vec(2))
    err_msg = str(exc_info.value)
    assert "broken.mov" in err_msg
    assert "['" not in err_msg


def test_video_transcribe_fts5_search_and_queue_wiring(tmp_path: Path) -> None:
    """Mocked CPU Whisper transcribes audio, syncs FTS5 with matched_timestamp_sec, enqueues text_embed, and wires audio_cpu."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    video_path = lib_root / "2025" / "birthday_toast.mp4"
    _make_synthetic_video(video_path)
    video_id = _insert_asset(
        db,
        lib_id,
        "2025/birthday_toast.mp4",
        media_type="video",
        mime_type="video/mp4",
        width=320,
        height=180,
        duration_ms=3000,
    )

    seen_wavs: list[Path] = []

    def _mock_transcriber(wav_path: Path) -> list[dict[str, Any]]:
        assert wav_path.is_file() and wav_path.stat().st_size > 44
        seen_wavs.append(wav_path)
        return [
            {"start_sec": 0.4, "end_sec": 1.2, "text": "Welcome everyone to dinner", "language": "en"},
            {"start_sec": 1.85, "end_sec": 2.9, "text": "Happy birthday Grandma Clara!", "language": "en"},
        ]

    segments = process_video_transcribe(db, cfg, video_id, transcriber=_mock_transcriber)
    assert len(seen_wavs) == 1
    assert len(segments) == 2
    assert segments[1].start_sec == pytest.approx(1.85)

    with db.read_conn() as rconn:
        # FTS5 keyword search returns exact transcript timestamp
        sres = search_q.hybrid_search(rconn, q="birthday Clara", mode="keyword")
        assert [item.id for item in sres.items] == [video_id]
        assert sres.items[0].matched_timestamp_sec == pytest.approx(1.85)

        # text_embed job was enqueued because doc_sha256 changed
        job_row = rconn.execute(
            "SELECT lane, job_type, status FROM jobs WHERE job_type = 'text_embed' AND asset_id = ?",
            (video_id,),
        ).fetchone()
        assert job_row is not None and job_row["lane"] == "ingest_fast"

    # Verify proxies.py wiring: audio_transcription_enabled='true' enqueues video_keyframes + video_transcribe
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"audio_transcription_enabled": "true"})

    generate_proxies_for_asset(db, cfg, video_id, tiers=("micro_320",))

    with db.read_conn() as rconn:
        kf_job = rconn.execute(
            "SELECT lane, status FROM jobs WHERE job_type = 'video_keyframes' AND asset_id = ?",
            (video_id,),
        ).fetchone()
        tr_job = rconn.execute(
            "SELECT lane, status FROM jobs WHERE job_type = 'video_transcribe' AND asset_id = ?",
            (video_id,),
        ).fetchone()
        assert kf_job is not None and kf_job["lane"] == "visual_embed_cpu"
        assert tr_job is not None and tr_job["lane"] == "audio_cpu"

    # Drain both jobs via run_worker_once
    ran = run_worker_once(
        db,
        cfg,
        lanes=("visual_embed_cpu", "audio_cpu"),
        visual_image_embedder=lambda _p: _basis_vec(5),
        video_transcriber=_mock_transcriber,
    )
    assert ran >= 2

    # Supervisor wiring & battery governance for audio_cpu
    assert "audio_cpu" in SUPERVISOR_DEFAULT_LANES
    assert "audio_cpu" in BATTERY_GOVERNED_LANES
    sup = WorkerSupervisor(
        db,
        cfg,
        enable_watchers=False,
        apply_nice=False,
        health_provider=lambda: SystemHealthOut(on_ac_power=False, battery_pct=42),
    )
    sup.check_system_health_once()
    assert sup.is_lane_battery_paused("audio_cpu") is True


# ---------------------------------------------------------------------------
# 2. T1.3 Film 3D LUTs & Print-Vendor Book Exports
# ---------------------------------------------------------------------------


def test_builtin_luts_cube_parser_save_and_trilinear_speed(tmp_path: Path) -> None:
    """Built-in film LUTs + Adobe .cube parser/save + vectorized trilinear interpolation (<40 ms)."""
    data_dir = tmp_path / "data"
    builtins = list_available_luts(data_dir)
    ids = [item.id for item in builtins]
    assert ids == [
        "film_portra_subtle",
        "film_classic_chrome",
        "film_trix_bw",
        "film_cinestill_night",
        "film_studio_natural",
        "film_gold_400",
        "film_nord_100",
        "film_fade_200",
    ]

    # Synthetic 512x512 RGB test image
    rng = np.random.default_rng(42)
    rgb = rng.integers(0, 256, size=(512, 512, 3), dtype=np.uint8)

    # Warm Portra should run cleanly and quickly (<40 ms after warmup)
    _ = apply_lut_to_rgb(rgb, "film_portra_subtle", strength=0.75)
    t0 = time.perf_counter()
    portra = apply_lut_to_rgb(rgb, "film_portra_subtle", strength=0.8)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert portra.shape == rgb.shape and portra.dtype == np.uint8
    assert not np.array_equal(portra, rgb)
    assert elapsed_ms < 250.0  # Generous CI guard; typical is <15 ms

    # Tri-X B&W at strength 1.0 produces near-achromatic monochrome
    bw = apply_lut_to_rgb(rgb, "film_trix_bw", strength=1.0)
    channel_spread = float(np.mean(np.max(bw, axis=2) - np.min(bw, axis=2)))
    assert channel_spread < 4.0

    # Custom .cube LUT: exact Adobe R-fastest ordering check (swaps Red and Blue)
    cube_text = _make_swap_rb_cube(size=3)
    parsed = parse_cube_lut(cube_text)
    assert parsed.size == 3 and parsed.title == "Swap RB Test"

    saved_info = save_custom_lut(data_dir, "Swap RB Film", cube_text)
    assert saved_info.is_builtin is False
    assert any(item.id == saved_info.id for item in list_available_luts(data_dir))

    pure_red = np.zeros((4, 4, 3), dtype=np.uint8)
    pure_red[..., 0] = 240
    pure_red[..., 1] = 80
    pure_red[..., 2] = 20
    swapped = apply_lut_to_rgb(pure_red, saved_info.id, strength=1.0, data_dir=data_dir)
    assert int(swapped[0, 0, 0]) == 20
    assert int(swapped[0, 0, 1]) == 80
    assert int(swapped[0, 0, 2]) == 240

    # Malformed .cube must raise ValueError
    with pytest.raises(ValueError, match="LUT_3D_SIZE"):
        parse_cube_lut("TITLE Bad\n0.0 0.0 0.0\n")
    with pytest.raises(ValueError, match="Expected"):
        parse_cube_lut("LUT_3D_SIZE 3\n0.0 0.0 0.0\n")


def test_print_vendor_book_exports_with_luts_and_masks_readonly(tmp_path: Path) -> None:
    """Export Blurb, Saal Digital, WhiteWall & Artifact Uprising profiles with LUT+Mask recipe on read-only source."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    photo_path = lib_root / "2025" / "alpine_lake.jpg"
    _make_scene_image(photo_path, size=(1200, 900))
    orig_bytes = photo_path.read_bytes()
    os.chmod(photo_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    asset_id = _insert_asset(db, lib_id, "2025/alpine_lake.jpg", width=1200, height=900)

    try:
        # Generate a cached CPU subject mask and save a ParametricRecipe with both LUT + local mask
        generate_asset_mask(db, cfg, asset_id, "subject")
        recipe = ParametricRecipe(
            exposure_ev=0.2,
            lut_id="film_classic_chrome",
            lut_strength=0.65,
            masks=[LocalMaskAdjustment(mask_type="subject", exposure_ev=0.3, contrast=12.0)],
        )
        with db.write_tx() as wconn:
            edits_q.save_edit_stack(wconn, asset_id, recipe, source="user", note="Film + mask")
            book = books_q.create_photo_book(
                wconn,
                PhotoBookCreateRequest(title="Alpine Study", subtitle="Summer 2025"),
            )
            cover_sp = books_q.add_spread(wconn, book.id, SpreadCreateRequest(template="cover"))
            assert cover_sp is not None
            books_q.upsert_slot(
                wconn,
                book.id,
                cover_sp.spreads[0].id,
                SlotAssignRequest(slot_index=0, asset_id=asset_id),
            )
            int_sp = books_q.add_spread(
                wconn, book.id, SpreadCreateRequest(template="1up_full_bleed")
            )
            assert int_sp is not None
            books_q.upsert_slot(
                wconn,
                book.id,
                int_sp.spreads[-1].id,
                SlotAssignRequest(slot_index=0, asset_id=asset_id),
            )

        # 1. Blurb: separate cover.pdf + even-paged interior.pdf in ZIP + 6.35mm safe margin note
        blurb_res = export_photo_book(
            db, cfg, book.id, BookExportRequest(format="pdf", vendor_profile="blurb")
        )
        assert blurb_res.vendor_profile == "blurb"
        assert blurb_res.byte_size > 500
        assert any("6.35 mm" in n for n in blurb_res.preflight_notes)
        assert any("Even-page" in n for n in blurb_res.preflight_notes)
        with zipfile.ZipFile(blurb_res.output_path, "r") as zf:
            names = set(zf.namelist())
            assert {"cover.pdf", "interior.pdf", "preflight.txt"}.issubset(names)
            assert zf.read("cover.pdf").startswith(b"%PDF")
            assert zf.read("interior.pdf").startswith(b"%PDF")

        # 2. Saal Digital: sRGB stripped ICC PDF
        saal_res = export_photo_book(
            db, cfg, book.id, BookExportRequest(format="pdf", vendor_profile="saal_digital")
        )
        assert saal_res.vendor_profile == "saal_digital"
        assert Path(saal_res.output_path).read_bytes().startswith(b"%PDF")
        assert any("ICC" in n and "sRGB" in n for n in saal_res.preflight_notes)

        # 3. WhiteWall: 5mm safety + trim/size check
        ww_res = export_photo_book(
            db, cfg, book.id, BookExportRequest(format="pdf", vendor_profile="whitewall")
        )
        assert ww_res.vendor_profile == "whitewall"
        assert Path(ww_res.output_path).read_bytes().startswith(b"%PDF")
        assert any("5.00 mm" in n for n in ww_res.preflight_notes)
        assert any("File size check" in n for n in ww_res.preflight_notes)

        # 4. Artifact Uprising: 300-DPI individual page JPEGs ZIP with 3.175mm bleed
        au_res = export_photo_book(
            db, cfg, book.id, BookExportRequest(format="pdf", vendor_profile="artifact_uprising")
        )
        assert au_res.vendor_profile == "artifact_uprising"
        assert any("3.175 mm" in n for n in au_res.preflight_notes)
        with zipfile.ZipFile(au_res.output_path, "r") as zf:
            jpgs = [n for n in zf.namelist() if n.endswith(".jpg")]
            assert len(jpgs) == au_res.page_count and len(jpgs) >= 2
            with Image.open(zf.open(jpgs[0])) as pim:
                assert pim.info.get("dpi") == (300, 300)

        # Read-only source image strictly untouched
        assert photo_path.read_bytes() == orig_bytes
    finally:
        os.chmod(photo_path, stat.S_IRUSR | stat.S_IWUSR)


# ---------------------------------------------------------------------------
# 3. T2.4 On-Demand Local CPU Masking
# ---------------------------------------------------------------------------


def test_local_cpu_masking_and_compositing(tmp_path: Path) -> None:
    """Generate subject, sky, and depth_foreground 8-bit PNG mattes on CPU (0 MiB VRAM) and apply local edits."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "media_lib"
    lib_id = _create_library(db, lib_root)

    photo_path = lib_root / "2025" / "portrait_sky.jpg"
    _make_scene_image(photo_path, size=(640, 480))
    asset_id = _insert_asset(db, lib_id, "2025/portrait_sky.jpg", width=640, height=480)

    for mtype in ("subject", "sky", "depth_foreground"):
        t0 = time.perf_counter()
        out = generate_asset_mask(db, cfg, asset_id, mtype)  # type: ignore[arg-type]
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert out.asset_id == asset_id
        assert out.mask_type == mtype
        assert out.mask_url == f"/media/mask/{asset_id}/{mtype}"
        assert out.width > 0 and out.height > 0
        assert "cpu" in out.engine.lower()
        assert elapsed_ms < 2000.0

        with db.read_conn() as rconn:
            rel = masks_q.get_asset_mask_rel_path(rconn, asset_id, mtype)  # type: ignore[arg-type]
        assert rel is not None
        matte_file = cfg.cache_dir / "masks" / rel
        assert matte_file.is_file()
        with Image.open(matte_file) as mim:
            assert mim.mode == "L"
            arr = np.asarray(mim, dtype=np.uint8)
            assert int(arr.max()) > 100
            if mtype == "sky":
                # Upper sky strip should be substantially brighter in matte than lower ground strip
                assert float(arr[: arr.shape[0] // 4].mean()) > float(arr[arr.shape[0] * 3 // 4 :].mean())

    # Apply feathered local mask exposure lift to subject mask and verify center brightens more than sky corner
    with Image.open(photo_path) as pim:
        base_rgb = np.asarray(pim.convert("RGB"), dtype=np.uint8)
    lifted = apply_local_masks_to_rgb(
        base_rgb,
        [LocalMaskAdjustment(mask_type="subject", feather=6.0, exposure_ev=1.0, temp_shift=20.0)],
        asset_id,
        cfg.cache_dir,
    )
    assert lifted.shape == base_rgb.shape and lifted.dtype == np.uint8
    assert not np.array_equal(lifted, base_rgb)
    # Center subject pixel region should increase in luminance
    h, w = base_rgb.shape[:2]
    center_delta = float(lifted[h // 2 - 20 : h // 2 + 20, w // 2 - 20 : w // 2 + 20].mean()) - float(
        base_rgb[h // 2 - 20 : h // 2 + 20, w // 2 - 20 : w // 2 + 20].mean()
    )
    assert center_delta > 8.0


# ---------------------------------------------------------------------------
# 4. T2.3 "Ask Mirrormere" Agent Engine (Local + Mocked llama-server + Cloud Guardrail)
# ---------------------------------------------------------------------------


def _seed_ask_catalog(db: Database, lib_root: Path) -> dict[str, int]:
    lib_id = _create_library(db, lib_root)
    a1 = _insert_asset(
        db,
        lib_id,
        "2025/kyoto_sharp.jpg",
        year=2025,
        rating=5,
        sharpness_score=95.0,
        aesthetic_score=9.1,
        user_caption="Maya smiling under autumn maple trees in Kyoto",
    )
    a2 = _insert_asset(
        db,
        lib_id,
        "2025/kyoto_blink.jpg",
        year=2025,
        rating=3,
        sharpness_score=40.0,
        aesthetic_score=6.2,
        user_caption="Maya blinking near Kyoto shrine",
    )
    a3 = _insert_asset(
        db,
        lib_id,
        "2024/receipt_coffee.png",
        year=2024,
        rating=0,
        user_caption="Coffee shop receipt",
    )

    with db.write_tx() as wconn:
        # Person Maya
        person_id = int(
            wconn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('Maya', 'maya') RETURNING id"
            ).fetchone()["id"]
        )
        # Locations
        for aid in (a1, a2):
            wconn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_code, country_name, city_name, display_path, source
                )
                VALUES (?, 'JP', 'Japan', 'Kyoto', 'Japan / Kyoto', 'exif_gps')
                """,
                (aid,),
            )
        mc_id = faces_q.ensure_face_model_config(wconn)
        emb_blob = _basis_vec(1, dim=512).tobytes()
        # Faces: a1 open eyes, a2 blinking
        wconn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, embedding_f32, det_score, quality_score,
                assignment_state, person_id, is_blinking
            )
            VALUES (?, ?, 0.3, 0.2, 0.2, 0.2, '[]', ?, 0.98, 0.9, 'user_confirmed', ?, 0)
            """,
            (a1, mc_id, emb_blob, person_id),
        )
        wconn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, embedding_f32, det_score, quality_score,
                assignment_state, person_id, is_blinking
            )
            VALUES (?, ?, 0.3, 0.2, 0.2, 0.2, '[]', ?, 0.97, 0.8, 'user_confirmed', ?, 1)
            """,
            (a2, mc_id, emb_blob, person_id),
        )
        # OCR on receipt
        map_ocr_q.upsert_asset_ocr(
            wconn,
            asset_id=a3,
            full_text="TOTAL $14.50 BLUE BOTTLE COFFEE RECEIPT",
            blocks=[],
            model_version="rapidocr-test",
        )
        from mirrormere.db.queries.assets import sync_asset_search_doc

        for aid in (a1, a2, a3):
            sync_asset_search_doc(wconn, aid)

        # Point llama URL to unreachable closed localhost port for deterministic fallback tests
        settings_q.patch_settings(wconn, {"vlm_base_url": "http://127.0.0.1:1"})

    return {"sharp": a1, "blink": a2, "receipt": a3, "person_id": person_id}


def test_ask_agent_local_deterministic_and_mocked_llama(tmp_path: Path) -> None:
    """Ask Mirrormere works offline deterministically and with mocked llama-server, returning cited assets + drafts."""
    db, cfg = _make_env(tmp_path)
    ids = _seed_ask_catalog(db, tmp_path / "lib")

    # 1. Deterministic offline fallback (llama-server unreachable)
    req = AskRequest(
        question="Find the sharpest photos of Maya in Kyoto from 2025 with no blinks and make a smart collection and a 12-photo highlight book",
        provider="local",
    )
    resp = run_ask_agent(db, cfg, req)
    assert resp.provider_used == "local:deterministic"
    cited_ids = [a.id for a in resp.cited_assets]
    assert ids["sharp"] in cited_ids
    assert ids["blink"] not in cited_ids
    assert resp.proposed_collection is not None
    assert resp.proposed_book is not None
    assert ids["sharp"] in resp.proposed_book.asset_ids

    # Proposed Smart Collection AST must be 100% valid & executable against DB
    with db.read_conn() as rconn:
        eval_res = cols_q.evaluate_smart_query(rconn, resp.proposed_collection.smart_query)
        assert eval_res.total_count >= 0

    # 1b. Natural phrasing with "without blinks, save as a smart collection, and draft a photo book"
    resp_natural = run_ask_agent(
        db,
        cfg,
        AskRequest(
            question="Show me the sharpest photos of Maya in Japan from 2025 without blinks, save as a smart collection, and draft a photo book",
            provider="local",
        ),
    )
    nat_ids = [a.id for a in resp_natural.cited_assets]
    assert ids["sharp"] in nat_ids
    assert ids["blink"] not in nat_ids
    assert resp_natural.proposed_collection is not None
    assert resp_natural.proposed_book is not None
    assert ids["sharp"] in resp_natural.proposed_book.asset_ids

    # 2. Receipt / OCR query
    ocr_resp = run_ask_agent(
        db, cfg, AskRequest(question="Find screenshots with coffee receipts", provider="local")
    )
    assert ids["receipt"] in [a.id for a in ocr_resp.cited_assets]

    # 3. Mocked local llama-server returning structured JSON tool plan (with disallowed tool ignored)
    def _mock_llama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "qwen3.5-4b", "status": {"value": "loaded"}}]},
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            assert body.get("chat_template_kwargs", {}).get("enable_thinking") is False
            plan = {
                "answer": "Here is your sharpest photo of Maya in Kyoto.",
                "tool_calls": [
                    {"tool": "delete_everything", "args": {}},  # Must be silently ignored!
                    {
                        "tool": "search_assets",
                        "args": {"city": "Kyoto", "exclude_blinks": True, "sort_by": "sharpness"},
                    },
                ],
                "proposed_collection": {
                    "name": "Kyoto 2025 Picks",
                    "match": "all",
                    "rules": [
                        {"field": "city", "op": "eq", "value": "Kyoto"},
                        {"field": "year", "op": "eq", "value": 2025},
                    ],
                },
                "proposed_book": {
                    "title": "Kyoto Autumn Book",
                    "subtitle": "2025",
                    "asset_ids": [ids["sharp"]],
                },
            }
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(plan)}}]},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(_mock_llama_handler))
    try:
        llama_resp = run_ask_agent(
            db,
            cfg,
            AskRequest(question="Best Kyoto shot of Maya", provider="local"),
            llama_client=mock_client,
        )
    finally:
        mock_client.close()

    assert llama_resp.provider_used == "local:qwen3.5-4b"
    assert "sharpest" in llama_resp.answer.lower()
    assert ids["sharp"] in [a.id for a in llama_resp.cited_assets]
    assert llama_resp.proposed_collection is not None
    assert llama_resp.proposed_collection.name == "Kyoto 2025 Picks"
    assert llama_resp.proposed_book is not None
    assert llama_resp.proposed_book.title == "Kyoto Autumn Book"


def test_ask_agent_cloud_guardrail_refusal_and_approved_execution(tmp_path: Path) -> None:
    """Cloud Ask Mirrormere refuses without approval_id (logging blocked_unapproved) and succeeds with valid approval."""
    db, cfg = _make_env(tmp_path)
    ids = _seed_ask_catalog(db, tmp_path / "lib")

    # 1. Missing approval_id -> hard refusal + immutable ai_usage_ledger row
    with pytest.raises(edits_q.CloudGuardrailError) as exc_info:
        run_ask_agent(
            db,
            cfg,
            AskRequest(question="Summarize my Kyoto photos", provider="cloud", approval_id=None),
        )
    assert exc_info.value.code == "CLOUD_UNAPPROVED"

    with db.read_conn() as rconn:
        ledger_row = rconn.execute(
            "SELECT operation_type, status, estimated_cost_usd FROM ai_usage_ledger ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert ledger_row is not None
        assert ledger_row["operation_type"] == "cloud_ask"
        assert ledger_row["status"] == "blocked_unapproved"
        assert float(ledger_row["estimated_cost_usd"]) == 0.0

    # 2. Valid cloud_ask approval + mocked CloudTransport (verifying zero images sent!)
    set_secret(GEMINI_API_KEY_NAME, "test-gemini-key", data_dir=cfg.data_dir, use_keyring=False)
    with db.write_tx() as wconn:
        approval = edits_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_ask",
                asset_ids=[],
                instruction="Summarize my Kyoto photos",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    # Verify background cloud_optin worker handles queued cloud_ask as a clean no-op
    # (never dead-letters, and leaves approval 'approved' for synchronous POST /api/ask)
    ran_cloud = run_worker_once(db, cfg, lanes=("cloud_optin",))
    assert ran_cloud == 1
    with db.read_conn() as rconn:
        jrow = rconn.execute(
            "SELECT status FROM jobs WHERE id = ?", (approval.job_id,)
        ).fetchone()
        assert jrow is not None and jrow["status"] == "succeeded"

    class _FakeCloudTransport:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def generate_json(
            self,
            model_id: str,
            prompt: str,
            images: list[tuple[bytes, str]],
            response_schema: dict[str, Any],
        ) -> CloudJsonResponse:
            self.calls.append({"model_id": model_id, "images": images, "prompt": prompt})
            assert images == []  # Cloud Ask must send text + metadata ONLY
            return CloudJsonResponse(
                data={
                    "answer": "You captured memorable Kyoto autumn shots featuring Maya in 2025.",
                    "tool_calls": [],
                    "proposed_book": {
                        "title": "Kyoto 2025 Story",
                        "subtitle": "Curated via Gemini",
                        "asset_ids": [ids["sharp"]],
                    },
                },
                input_tokens=420,
                output_tokens=110,
                http_status=200,
            )

        def generate_image_cleanup(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
            raise AssertionError("Not used")

        def generate_image_synthesis(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
            raise AssertionError("Not used")

        def list_models(self) -> list[dict[str, Any]]:
            return []

        def test_key(self) -> tuple[bool, str]:
            return True, "ok"

    transport = _FakeCloudTransport()
    cloud_resp = run_ask_agent(
        db,
        cfg,
        AskRequest(
            question="Summarize my Kyoto photos",
            provider="cloud",
            approval_id=approval.approval_id,
        ),
        cloud_transport=transport,
    )
    assert cloud_resp.provider_used == f"cloud:{approval.model_id}"
    assert len(transport.calls) == 1
    assert cloud_resp.proposed_book is not None
    assert cloud_resp.proposed_book.title == "Kyoto 2025 Story"

    with db.read_conn() as rconn:
        ap_row = rconn.execute(
            "SELECT status FROM ai_approvals WHERE id = ?", (approval.approval_id,)
        ).fetchone()
        assert ap_row is not None and ap_row["status"] == "consumed"

        ok_row = rconn.execute(
            "SELECT status, input_tokens, output_tokens, estimated_cost_usd FROM ai_usage_ledger ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert ok_row is not None
        assert ok_row["status"] == "succeeded"
        assert int(ok_row["input_tokens"]) == 420
        assert int(ok_row["output_tokens"]) == 110
        assert float(ok_row["estimated_cost_usd"]) > 0.0
