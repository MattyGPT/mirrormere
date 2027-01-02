"""Video Intelligence worker: ffmpeg scene keyframes, hover-scrub WebP sprites, 512-d CPU CLIP & CPU Whisper."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import enqueue_job, record_journal_event
from mirrormere.db.queries.settings import get_setting
from mirrormere.db.queries.video_intel import (
    replace_video_transcript,
    upsert_video_keyframes,
)
from mirrormere.models import VideoTranscriptSegmentOut
from mirrormere.worker.handlers.visual_embed import (
    DEFAULT_VISUAL_IMAGE_MODEL,
    _get_cpu_image_embedder,
    _normalize_visual_vec,
)

logger = logging.getLogger(__name__)

DEFAULT_WHISPER_MODEL = "large-v3-turbo"
KEYFRAME_MAX_EDGE = 320
SPRITE_FRAME_WIDTH = 160
SPRITE_MAX_DIM = 16000
SCENE_CHANGE_THRESHOLD = 0.28
FULL_SCENE_DETECT_MAX_DURATION_SEC = 45.0
KEYFRAME_SCENE_DETECT_MAX_DURATION_SEC = 180.0
SCENE_DETECT_TIMEOUT_SEC = 45.0
SEEK_FRAME_TIMEOUT_SEC = 15.0
FAST_SEEK_TOTAL_BUDGET_SEC = 90.0
UNIFORM_FALLBACK_TIMEOUT_SEC = 45.0
SINGLE_FRAME_TIMEOUT_SEC = 20.0

_PTS_TIME_RE = re.compile(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)")


class _NoVideoStreamError(RuntimeError):
    """Raised internally when a container has no decodable video stream."""

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODELS: dict[str, Any] = {}
VIDEO_PROXY_MAX_WIDTH = 1280
VIDEO_PROXY_MAX_HEIGHT = 720
VIDEO_PROXY_TIMEOUT_SEC = 600.0


def clear_whisper_cache() -> int:
    """Release cached faster-whisper CPU models during worker idle periods."""
    with _WHISPER_LOCK:
        count = len(_WHISPER_MODELS)
        _WHISPER_MODELS.clear()
        return count


def video_proxy_rel_path(asset_id: int, fmt: str = "mp4") -> str:
    """Return canonical relative path under CACHE_DIR/video_proxies/."""
    shard = f"{int(asset_id) % 256:02x}"
    ext = "webm" if fmt == "webm" else "mp4"
    return f"{shard}/{int(asset_id)}.{ext}"


def generate_video_proxy(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    force: bool = False,
    fmt: str = "mp4",
) -> dict[str, Any]:
    """Transcode a browser-universal 720p video proxy under CACHE_DIR/video_proxies/.

    Supports:
    - `fmt="mp4"` (default): H.264/AAC faststart MP4 (universal for Safari/iOS/Chrome/Edge).
    - `fmt="webm"`: royalty-free VP9/Opus WebM (guaranteed playback in open-source Linux Chromium/Vivaldi
      builds even without proprietary H.264 codecs).

    Opens original strictly read-only, writes atomically via temp file + `os.replace`,
    records `assets.video_proxy_rel_path` (for primary MP4), and emits an `asset_updated` event.
    """
    clean_fmt = fmt.strip().lower()
    if clean_fmt not in ("mp4", "webm"):
        raise ValueError(f"Unsupported video proxy format: {fmt!r}")

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id, a.library_id, a.rel_path, a.media_type, a.status,
                a.video_proxy_rel_path, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
    if row is None:
        raise ValueError(f"Asset {asset_id} not found")

    if str(row["status"]) != "active" or str(row["media_type"]) not in ("video", "live_photo_motion"):
        return {
            "asset_id": int(asset_id),
            "skipped": True,
            "video_proxy_rel_path": None,
            "proxy_path": None,
            "byte_size": 0,
        }

    rel_path = video_proxy_rel_path(int(asset_id), fmt=clean_fmt)
    proxy_root = config.cache_dir / "video_proxies"
    target_path = proxy_root / rel_path

    is_cached = (
        not force
        and target_path.is_file()
        and target_path.stat().st_size > 0
        and (clean_fmt == "webm" or row["video_proxy_rel_path"] == rel_path)
    )
    if is_cached:
        return {
            "asset_id": int(asset_id),
            "skipped": False,
            "cached": True,
            "video_proxy_rel_path": rel_path,
            "proxy_path": str(target_path),
            "byte_size": int(target_path.stat().st_size),
        }

    src_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
    if not src_path.is_file():
        raise FileNotFoundError(f"Video source file for asset {asset_id} not found: {src_path}")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH; cannot generate video proxy")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target_path.parent
        / f".tmp.{int(asset_id)}.{os.getpid()}.{threading.get_ident()}.{clean_fmt}"
    )
    scale_filter = (
        f"scale='min({VIDEO_PROXY_MAX_WIDTH},iw)':'min({VIDEO_PROXY_MAX_HEIGHT},ih)':"
        "force_original_aspect_ratio=decrease,"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    if clean_fmt == "webm":
        cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            scale_filter,
            "-c:v",
            "libvpx-vp9",
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
            "-crf",
            "32",
            "-b:v",
            "0",
            "-row-mt",
            "1",
            "-tile-columns",
            "2",
            "-threads",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "libopus",
            "-b:a",
            "128k",
            "-ac",
            "2",
            str(tmp_path),
        ]
    else:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(src_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            scale_filter,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(tmp_path),
        ]
    try:
        rc, stderr, timed_out = _run_ffmpeg(cmd, timeout=VIDEO_PROXY_TIMEOUT_SEC)
        if timed_out:
            raise RuntimeError(
                f"ffmpeg video proxy timed out after {VIDEO_PROXY_TIMEOUT_SEC:.0f}s for {src_path.name}"
            )
        if rc != 0 or not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            if _is_no_video_stream_error(stderr):
                return {
                    "asset_id": int(asset_id),
                    "skipped": True,
                    "video_proxy_rel_path": None,
                    "proxy_path": None,
                    "byte_size": 0,
                }
            detail = _summarize_ffmpeg_stderr(stderr) or f"exit code {rc}"
            raise RuntimeError(f"ffmpeg video proxy failed for {src_path.name}: {detail}")
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()

    byte_size = int(target_path.stat().st_size)
    if clean_fmt == "mp4":
        with db.write_tx() as wconn:
            wconn.execute(
                """
                UPDATE assets
                SET video_proxy_rel_path = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                """,
                (rel_path, int(asset_id)),
            )
            record_journal_event(
                wconn,
                "asset_updated",
                {
                    "asset_id": int(asset_id),
                    "action": "video_proxy_ready",
                    "video_proxy_rel_path": rel_path,
                },
            )

    return {
        "asset_id": int(asset_id),
        "skipped": False,
        "cached": False,
        "video_proxy_rel_path": rel_path,
        "proxy_path": str(target_path),
        "byte_size": byte_size,
    }


def _get_cpu_whisper_model(model_name: str = DEFAULT_WHISPER_MODEL) -> Any:
    """Lazily initialize faster-whisper strictly on CPU int8 (0 MiB VRAM)."""
    clean_name = (model_name or DEFAULT_WHISPER_MODEL).strip() or DEFAULT_WHISPER_MODEL
    with _WHISPER_LOCK:
        cached = _WHISPER_MODELS.get(clean_name)
        if cached is not None:
            return cached

        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-whisper model %s strictly on CPU (compute_type=int8, cpu_threads=4, 0 MiB VRAM)",
            clean_name,
        )
        instance = WhisperModel(
            clean_name,
            device="cpu",
            compute_type="int8",
            cpu_threads=4,
        )
        _WHISPER_MODELS[clean_name] = instance
        return instance


def _probe_video_duration_sec(src_path: Path, db_duration_ms: int | None) -> float:
    """Return video duration in seconds from DB metadata or ffprobe fallback (read-only)."""
    if db_duration_ms is not None and int(db_duration_ms) > 0:
        return round(float(db_duration_ms) / 1000.0, 3)

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(src_path),
            ],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        if proc.returncode == 0:
            raw = proc.stdout.strip()
            if raw and raw.lower() != "n/a":
                val = float(raw)
                if math.isfinite(val) and val > 0.0:
                    return round(val, 3)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return 0.0


def _write_pil_webp_atomic(img: Image.Image, target_path: Path, *, quality: int = 80) -> None:
    """Atomically write an RGB Pillow image as WebP without touching originals."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target_path.parent
        / f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.webp"
    )
    try:
        img.convert("RGB").save(tmp_path, format="WEBP", quality=quality, method=4)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _parse_showinfo_timestamps(stderr_text: str) -> list[float]:
    timestamps: list[float] = []
    for match in _PTS_TIME_RE.finditer(stderr_text):
        try:
            timestamps.append(round(float(match.group(1)), 3))
        except ValueError:
            continue
    return timestamps


def _summarize_ffmpeg_stderr(stderr_raw: str | bytes | None, *, max_chars: int = 360) -> str:
    """Return a concise diagnostic tail of ffmpeg stderr (never verbose input metadata headers)."""
    if stderr_raw is None:
        return ""
    text = (
        stderr_raw.decode("utf-8", errors="replace")
        if isinstance(stderr_raw, bytes)
        else str(stderr_raw)
    )
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    tail = " | ".join(lines[-5:])
    if len(tail) > max_chars:
        return f"...{tail[-(max_chars - 3):]}"
    return tail


def _is_no_video_stream_error(stderr_text: str) -> bool:
    lower = (stderr_text or "").lower()
    return (
        "matches no streams" in lower
        or "does not contain any stream" in lower
        or "invalid stream specifier" in lower
        or "no video" in lower
    )


def _run_ffmpeg(cmd: list[str], *, timeout: float) -> tuple[int | None, str, bool]:
    """Run an ffmpeg command with timeout protection; returns (returncode, stderr, timed_out)."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, proc.stderr or "", False
    except subprocess.TimeoutExpired as exc:
        return None, _summarize_ffmpeg_stderr(exc.stderr), True


def _extract_frames_fast_seek(
    ffmpeg: str,
    src_path: Path,
    seek_dir: Path,
    *,
    duration_sec: float,
    target_count: int,
) -> tuple[list[tuple[float, Path]], str, bool]:
    """Extract evenly spaced keyframes via fast input-side `-ss` seeks (O(target_count), 50x faster on 4K60)."""
    seek_dir.mkdir(parents=True, exist_ok=True)
    count = max(1, int(target_count))
    safe_end = max(0.0, duration_sec - 0.05)
    started = time.monotonic()

    extracted: list[tuple[float, Path]] = []
    last_err = ""
    timed_out_count = 0

    for idx in range(count):
        if extracted and (time.monotonic() - started) >= FAST_SEEK_TOTAL_BUDGET_SEC:
            logger.info(
                "Fast-seek keyframe budget (%.0fs) reached after %d/%d frames for %s",
                FAST_SEEK_TOTAL_BUDGET_SEC,
                len(extracted),
                count,
                src_path.name,
            )
            break

        if count == 1 or safe_end <= 0.0:
            ts = 0.0
        else:
            ts = min(safe_end, round((duration_sec * (idx + 0.5)) / float(count), 3))

        out_path = seek_dir / f"seek_{idx:04d}.jpg"
        seek_cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(src_path),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-frames:v",
            "1",
            "-update",
            "1",
            "-vf",
            f"scale='min({KEYFRAME_MAX_EDGE},iw)':-2:flags=lanczos,format=yuv420p",
            "-strict",
            "unofficial",
            "-q:v",
            "3",
            str(out_path),
        ]
        rc, stderr, timed_out = _run_ffmpeg(seek_cmd, timeout=SEEK_FRAME_TIMEOUT_SEC)
        if rc == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            extracted.append((ts, out_path))
            continue

        if timed_out:
            timed_out_count += 1
            last_err = f"fast-seek at {ts:.1f}s timed out after {SEEK_FRAME_TIMEOUT_SEC:.0f}s"
            if timed_out_count >= 3 and not extracted:
                break
            continue

        if stderr:
            last_err = _summarize_ffmpeg_stderr(stderr)
            if not extracted and _is_no_video_stream_error(stderr):
                return [], last_err, True

    return extracted, last_err, False


def _extract_frames_with_ffmpeg(
    ffmpeg: str,
    src_path: Path,
    tmp_dir: Path,
    *,
    duration_sec: float,
    max_frames: int,
) -> list[tuple[float, Path]]:
    """Extract keyframes quickly and resiliently across short clips and long 4K60/HDR videos.

    - Short clips (<= 45s): full-frame scene-change detection with timeout protection.
    - Medium clips (45s–180s): keyframe-only (`-skip_frame nokey`) scene-change detection.
    - Long videos (> 180s) or any scene-detect timeout/sparse result: fast input-side `-ss`
      uniform keyframe seeks (O(max_frames), resilient to corrupt tails and 10-bit HDR/DV).
    - Final fallbacks: sequential uniform sampling (when duration is unknown) and single-frame t=0.
    """
    notes: list[str] = []
    last_err = ""
    scene_files: list[Path] = []
    scene_ts: list[float] = []

    # Pass 1: Scene-change detection for short/medium clips only
    if duration_sec <= KEYFRAME_SCENE_DETECT_MAX_DURATION_SEC:
        use_keyframe_only = duration_sec > FULL_SCENE_DETECT_MAX_DURATION_SEC
        scene_dir = tmp_dir / "scene"
        scene_dir.mkdir(parents=True, exist_ok=True)
        scene_pattern = str(scene_dir / "scene_%04d.jpg")
        scene_cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "info",
        ]
        if use_keyframe_only:
            scene_cmd.extend(["-skip_frame", "nokey"])
        scene_cmd.extend(
            [
                "-i",
                str(src_path),
                "-map",
                "0:v:0",
                "-an",
                "-sn",
                "-dn",
                "-vf",
                (
                    f"select='eq(n,0)+gt(scene,{SCENE_CHANGE_THRESHOLD})',"
                    f"scale='min({KEYFRAME_MAX_EDGE},iw)':-2:flags=lanczos,"
                    "format=yuv420p,showinfo"
                ),
                "-strict",
                "unofficial",
                "-fps_mode",
                "vfr",
                "-frames:v",
                str(max_frames),
                "-q:v",
                "3",
                scene_pattern,
            ]
        )
        rc, scene_stderr, timed_out = _run_ffmpeg(scene_cmd, timeout=SCENE_DETECT_TIMEOUT_SEC)
        scene_files = sorted(scene_dir.glob("scene_*.jpg"))
        scene_ts = _parse_showinfo_timestamps(scene_stderr)

        if not scene_files and _is_no_video_stream_error(scene_stderr):
            raise _NoVideoStreamError(
                f"No decodable video stream in {src_path.name}: {_summarize_ffmpeg_stderr(scene_stderr)}"
            )

        if timed_out:
            notes.append(f"scene-detect timed out after {SCENE_DETECT_TIMEOUT_SEC:.0f}s")
            logger.warning(
                "ffmpeg scene-detect timed out after %.0fs for %s; falling back to fast-seek keyframes",
                SCENE_DETECT_TIMEOUT_SEC,
                src_path.name,
            )
        else:
            min_scene_frames = min(4, max_frames) if use_keyframe_only else 2
            if len(scene_files) >= min_scene_frames:
                paired: list[tuple[float, Path]] = []
                for idx, fp in enumerate(scene_files[:max_frames]):
                    if idx < len(scene_ts):
                        ts = scene_ts[idx]
                    elif duration_sec > 0.0 and len(scene_files) > 1:
                        ts = round((duration_sec * idx) / float(len(scene_files) - 1), 3)
                    else:
                        ts = float(idx)
                    paired.append((ts, fp))
                return paired
            if rc not in (0, None) and scene_stderr:
                last_err = _summarize_ffmpeg_stderr(scene_stderr)

    # Pass 2: Fast input-side `-ss` uniform keyframe seeks (primary for long videos, fast fallback otherwise)
    if duration_sec > 0.2:
        if duration_sec > FULL_SCENE_DETECT_MAX_DURATION_SEC:
            target_count = max_frames
        else:
            target_count = max(2, min(max_frames, max(4, int(round(duration_sec * 1.5)))))

        seek_frames, seek_err, no_video_stream = _extract_frames_fast_seek(
            ffmpeg,
            src_path,
            tmp_dir / "seek",
            duration_sec=duration_sec,
            target_count=target_count,
        )
        if no_video_stream:
            raise _NoVideoStreamError(f"No decodable video stream in {src_path.name}: {seek_err}")
        if seek_frames:
            return seek_frames
        if seek_err:
            last_err = seek_err

    # Pass 3: Sequential uniform interval fallback (used when duration is unknown or container is non-seekable)
    uniform_dir = tmp_dir / "uniform"
    uniform_dir.mkdir(parents=True, exist_ok=True)
    uniform_pattern = str(uniform_dir / "u_%04d.jpg")

    if duration_sec > 0.2:
        target_count = max(2, min(max_frames, max(4, int(round(duration_sec * 1.5)))))
        fps_rate = max(0.05, float(target_count) / duration_sec)
    else:
        fps_rate = 2.0

    uniform_cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
    ]
    if duration_sec > FULL_SCENE_DETECT_MAX_DURATION_SEC:
        uniform_cmd.extend(["-skip_frame", "nokey"])
    uniform_cmd.extend(
        [
            "-i",
            str(src_path),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            (
                f"fps={fps_rate:.4f},"
                f"scale='min({KEYFRAME_MAX_EDGE},iw)':-2:flags=lanczos,"
                "format=yuv420p,showinfo"
            ),
            "-strict",
            "unofficial",
            "-frames:v",
            str(max_frames),
            "-q:v",
            "3",
            uniform_pattern,
        ]
    )
    u_rc, u_stderr, u_timed_out = _run_ffmpeg(uniform_cmd, timeout=UNIFORM_FALLBACK_TIMEOUT_SEC)
    u_files = sorted(uniform_dir.glob("u_*.jpg"))
    u_ts = _parse_showinfo_timestamps(u_stderr)

    if not u_files and _is_no_video_stream_error(u_stderr):
        raise _NoVideoStreamError(
            f"No decodable video stream in {src_path.name}: {_summarize_ffmpeg_stderr(u_stderr)}"
        )

    if u_files:
        paired_u: list[tuple[float, Path]] = []
        count = len(u_files[:max_frames])
        for idx, fp in enumerate(u_files[:max_frames]):
            if idx < len(u_ts):
                ts = u_ts[idx]
            elif duration_sec > 0.0 and count > 1:
                ts = round((duration_sec * idx) / float(count - 1), 3)
            else:
                ts = float(idx)
            paired_u.append((ts, fp))
        return paired_u

    if u_timed_out:
        notes.append(f"uniform-fallback timed out after {UNIFORM_FALLBACK_TIMEOUT_SEC:.0f}s")
    elif u_rc not in (0, None) and u_stderr:
        last_err = _summarize_ffmpeg_stderr(u_stderr)

    # Pass 4: ultra-short / single-frame fallback at t=0.0
    if scene_files:
        return [(scene_ts[0] if scene_ts else 0.0, scene_files[0])]

    single_path = tmp_dir / "single_0001.jpg"
    single_cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        "1",
        "-update",
        "1",
        "-vf",
        f"scale='min({KEYFRAME_MAX_EDGE},iw)':-2:flags=lanczos,format=yuv420p",
        "-strict",
        "unofficial",
        "-q:v",
        "3",
        str(single_path),
    ]
    s_rc, s_stderr, s_timed_out = _run_ffmpeg(single_cmd, timeout=SINGLE_FRAME_TIMEOUT_SEC)
    if s_rc == 0 and single_path.is_file() and single_path.stat().st_size > 0:
        return [(0.0, single_path)]

    if _is_no_video_stream_error(s_stderr):
        raise _NoVideoStreamError(
            f"No decodable video stream in {src_path.name}: {_summarize_ffmpeg_stderr(s_stderr)}"
        )

    if s_timed_out:
        notes.append(f"single-frame timed out after {SINGLE_FRAME_TIMEOUT_SEC:.0f}s")
    elif s_stderr:
        last_err = _summarize_ffmpeg_stderr(s_stderr)

    detail_parts = [*notes]
    if last_err:
        detail_parts.append(last_err)
    detail = "; ".join(detail_parts) if detail_parts else f"ffmpeg exited with code {s_rc}"
    raise RuntimeError(f"ffmpeg failed to extract keyframes from {src_path.name}: {detail[:400]}")


def _build_sprite_sheet(
    frame_paths: list[Path],
    target_path: Path,
    *,
    duration_sec: float,
) -> dict[str, Any]:
    """Stitch compact horizontal WebP hover-scrub sprite sheet and return sprite_meta."""
    frames: list[Image.Image] = []
    frame_w = SPRITE_FRAME_WIDTH
    frame_h = 90

    for fp in frame_paths:
        with Image.open(fp) as im:
            rgb = im.convert("RGB")
            if not frames:
                aspect = float(rgb.height) / float(max(rgb.width, 1))
                frame_w = min(SPRITE_FRAME_WIDTH, max(64, int(rgb.width)))
                frame_h = max(32, int(round(frame_w * aspect)))
                # Ensure even dimensions for clean WebP encoding
                frame_w = max(32, frame_w - (frame_w % 2))
                frame_h = max(32, frame_h - (frame_h % 2))
            resized = rgb.resize((frame_w, frame_h), Image.Resampling.LANCZOS)
            frames.append(resized)

    frame_count = len(frames)
    max_cols = max(1, SPRITE_MAX_DIM // max(frame_w, 1))
    cols = min(frame_count, max_cols)
    rows = int(math.ceil(float(frame_count) / float(cols)))

    sheet = Image.new("RGB", (cols * frame_w, rows * frame_h), color=(16, 18, 22))
    for idx, frame in enumerate(frames):
        col = idx % cols
        row = idx // cols
        sheet.paste(frame, (col * frame_w, row * frame_h))

    _write_pil_webp_atomic(sheet, target_path, quality=76)

    return {
        "cols": cols,
        "rows": rows,
        "frame_count": frame_count,
        "frame_width": frame_w,
        "frame_height": frame_h,
        "duration_sec": round(float(duration_sec), 3),
    }


def process_video_keyframes(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    image_embedder: Callable[[Path], Any] | None = None,
    max_frames: int = 24,
) -> dict[str, Any]:
    """Extract scene keyframes, stitch hover-scrub WebP sprite, and embed keyframes on CPU ONNX.

    Skips Live Photo `.mov` companions (`media_type != 'video'`) and opens originals strictly read-only.
    """
    clamped_max = max(1, min(int(max_frames), 64))

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id, a.library_id, a.rel_path, a.media_type, a.status, a.duration_ms,
                l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")

        resolved_image_model = (
            get_setting(rconn, "visual_embed_model", DEFAULT_VISUAL_IMAGE_MODEL)
            or DEFAULT_VISUAL_IMAGE_MODEL
        ).strip()

    if str(row["status"]) != "active" or str(row["media_type"]) != "video":
        return {
            "asset_id": int(asset_id),
            "skipped": True,
            "keyframes_count": 0,
            "sprite_url": None,
            "sprite_rel_path": None,
            "sprite_meta": None,
            "keyframes": [],
        }

    src_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
    if not src_path.is_file():
        raise FileNotFoundError(f"Video source file for asset {asset_id} not found: {src_path}")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH; cannot extract video keyframes")

    duration_sec = _probe_video_duration_sec(src_path, row["duration_ms"])
    shard = f"{int(asset_id) % 256:02x}"
    kf_root = config.cache_dir / "video_keyframes"
    sprite_root = config.cache_dir / "video_sprites"

    with tempfile.TemporaryDirectory(prefix="mirrormere_vkf_") as tmp_name:
        tmp_dir = Path(tmp_name)
        try:
            extracted = _extract_frames_with_ffmpeg(
                ffmpeg,
                src_path,
                tmp_dir,
                duration_sec=duration_sec,
                max_frames=clamped_max,
            )
        except _NoVideoStreamError as exc:
            logger.info("Skipping video_keyframes for asset %d: %s", asset_id, exc)
            return {
                "asset_id": int(asset_id),
                "skipped": True,
                "keyframes_count": 0,
                "sprite_url": None,
                "sprite_rel_path": None,
                "sprite_meta": None,
                "keyframes": [],
            }

        # If duration wasn't available from container metadata, infer from final frame timestamp
        if duration_sec <= 0.0 and extracted:
            duration_sec = max(0.5, float(extracted[-1][0]))

        saved_kf_paths: list[Path] = []
        saved_kf_entries: list[dict[str, Any]] = []
        for idx, (ts_sec, raw_fp) in enumerate(extracted):
            rel_path = f"{shard}/{int(asset_id)}_{idx}.webp"
            target_kf = kf_root / rel_path
            with Image.open(raw_fp) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((KEYFRAME_MAX_EDGE, KEYFRAME_MAX_EDGE), Image.Resampling.LANCZOS)
                kf_w, kf_h = rgb.size
                _write_pil_webp_atomic(rgb, target_kf, quality=78)
            saved_kf_paths.append(target_kf)
            saved_kf_entries.append(
                {
                    "timestamp_sec": round(float(ts_sec), 3),
                    "rel_path": rel_path,
                    "width": int(kf_w),
                    "height": int(kf_h),
                }
            )

        sprite_rel_path = f"{shard}/{int(asset_id)}.webp"
        sprite_path = sprite_root / sprite_rel_path
        sprite_meta = _build_sprite_sheet(
            saved_kf_paths,
            sprite_path,
            duration_sec=duration_sec,
        )

    # Embed keyframes via injected image_embedder or CPU ONNX CLIP (0 MiB VRAM)
    if image_embedder is not None:
        for entry, kf_path in zip(saved_kf_entries, saved_kf_paths, strict=True):
            _, vec_bytes = _normalize_visual_vec(image_embedder(kf_path))
            entry["embedding"] = vec_bytes
    else:
        img_model = _get_cpu_image_embedder(resolved_image_model)
        raw_vecs = list(img_model.embed(saved_kf_paths))
        for entry, raw_vec in zip(saved_kf_entries, raw_vecs, strict=True):
            _, vec_bytes = _normalize_visual_vec(raw_vec)
            entry["embedding"] = vec_bytes

    with db.write_tx() as wconn:
        persisted_kfs = upsert_video_keyframes(
            wconn,
            int(asset_id),
            saved_kf_entries,
            sprite_rel_path=sprite_rel_path,
            sprite_meta=sprite_meta,
        )

    return {
        "asset_id": int(asset_id),
        "skipped": False,
        "keyframes_count": len(persisted_kfs),
        "sprite_url": f"/media/video-sprite/{int(asset_id)}",
        "sprite_rel_path": sprite_rel_path,
        "sprite_meta": sprite_meta,
        "keyframes": persisted_kfs,
    }


def _extract_audio_wav_readonly(ffmpeg: str, src_path: Path, wav_path: Path) -> bool:
    """Extract 16kHz mono PCM WAV from video read-only. Returns False if video has no audio stream."""
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-y",
        str(wav_path),
    ]
    rc, stderr, timed_out = _run_ffmpeg(cmd, timeout=180.0)
    if timed_out:
        detail = f": {stderr}" if stderr else ""
        raise RuntimeError(
            f"ffmpeg audio extraction timed out after 180s for {src_path.name}{detail}"
        )
    if rc == 0 and wav_path.is_file() and wav_path.stat().st_size > 44:
        return True

    stderr_lower = stderr.lower()
    if (
        "does not contain any stream" in stderr_lower
        or "matches no streams" in stderr_lower
        or "no audio" in stderr_lower
        or (rc == 0 and (not wav_path.is_file() or wav_path.stat().st_size <= 44))
    ):
        return False

    summary = _summarize_ffmpeg_stderr(stderr) or f"exit code {rc}"
    raise RuntimeError(f"ffmpeg audio extraction failed for {src_path.name}: {summary}")


def _write_silent_wav(wav_path: Path, duration_sec: float = 0.1, sample_rate: int = 16000) -> None:
    """Write a tiny silent 16kHz mono WAV (used only for mocked transcribers on silent test clips)."""
    n_samples = max(160, int(round(duration_sec * sample_rate)))
    silence = np.zeros(n_samples, dtype=np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(silence.tobytes())


def _normalize_transcript_segments(
    raw_output: Any,
    default_language: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize faster-whisper `(segments, info)` or injectable test transcriber outputs."""
    detected_lang = default_language
    items: Any = raw_output

    if isinstance(raw_output, tuple) and len(raw_output) == 2:
        items, info = raw_output
        lang_attr = getattr(info, "language", None)
        if lang_attr:
            detected_lang = str(lang_attr).strip() or detected_lang
        elif isinstance(info, dict) and info.get("language"):
            detected_lang = str(info["language"]).strip() or detected_lang

    if items is None:
        return []

    out: list[dict[str, Any]] = []
    if isinstance(items, Iterable):
        for seg in items:
            if isinstance(seg, dict):
                text = str(seg.get("text", "")).strip()
                if not text:
                    continue
                start_sec = float(seg.get("start_sec", seg.get("start", 0.0)))
                end_sec = float(seg.get("end_sec", seg.get("end", start_sec)))
                lang = seg.get("language") or detected_lang
            else:
                text = str(getattr(seg, "text", "") or "").strip()
                if not text:
                    continue
                start_sec = float(getattr(seg, "start_sec", getattr(seg, "start", 0.0)))
                end_sec = float(getattr(seg, "end_sec", getattr(seg, "end", start_sec)))
                lang = getattr(seg, "language", None) or detected_lang

            out.append(
                {
                    "start_sec": round(max(0.0, start_sec), 3),
                    "end_sec": round(max(start_sec, end_sec), 3),
                    "text": text,
                    "language": str(lang).strip() if lang else None,
                }
            )
    return out


def process_video_transcribe(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    transcriber: Callable[[Path], Any] | None = None,
    enqueue_downstream: bool = True,
) -> list[VideoTranscriptSegmentOut]:
    """Transcribe a video's audio strictly on CPU (faster-whisper int8, 0 MiB VRAM) and sync FTS5.

    Skips non-video assets (including Live Photo `.mov` companions). Enqueues `text_embed`
    when `asset_search_docs.doc_sha256` changes.
    """
    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id, a.library_id, a.rel_path, a.media_type, a.status,
                l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")

        whisper_model = (
            get_setting(rconn, "whisper_model", DEFAULT_WHISPER_MODEL) or DEFAULT_WHISPER_MODEL
        ).strip()

    if str(row["status"]) != "active" or str(row["media_type"]) != "video":
        return []

    src_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
    if not src_path.is_file():
        raise FileNotFoundError(f"Video source file for asset {asset_id} not found: {src_path}")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found in PATH; cannot extract video audio for transcription")

    normalized_segments: list[dict[str, Any]] = []
    model_version = f"faster-whisper/{whisper_model}"

    with tempfile.TemporaryDirectory(prefix="mirrormere_vtr_") as tmp_name:
        wav_path = Path(tmp_name) / "audio_16k.wav"
        has_audio = _extract_audio_wav_readonly(ffmpeg, src_path, wav_path)

        if not has_audio and transcriber is None:
            logger.debug("Video asset %d has no audio track; recording empty transcript.", asset_id)
            normalized_segments = []
        else:
            if not has_audio and transcriber is not None:
                _write_silent_wav(wav_path)

            if transcriber is not None:
                raw_out = transcriber(wav_path)
                model_version = str(getattr(transcriber, "model_version", model_version))
                normalized_segments = _normalize_transcript_segments(raw_out)
            else:
                model = _get_cpu_whisper_model(whisper_model)
                segments_iter, info = model.transcribe(str(wav_path), vad_filter=True)
                normalized_segments = _normalize_transcript_segments((segments_iter, info))

    with db.write_tx() as wconn:
        prev_row = wconn.execute(
            "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
            (int(asset_id),),
        ).fetchone()
        prev_sha = str(prev_row["doc_sha256"]) if prev_row is not None else None

        saved_segments = replace_video_transcript(
            wconn,
            int(asset_id),
            normalized_segments,
            model_version=model_version,
        )

        new_row = wconn.execute(
            "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
            (int(asset_id),),
        ).fetchone()
        new_sha = str(new_row["doc_sha256"]) if new_row is not None else None

        if enqueue_downstream and new_sha is not None and new_sha != prev_sha:
            enqueue_job(
                wconn,
                lane="ingest_fast",
                job_type="text_embed",
                dedupe_key=f"text_embed:{int(asset_id)}",
                priority=80,
                asset_id=int(asset_id),
            )

    return saved_segments
