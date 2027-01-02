"""Pre-rendered immutable Share Gallery bundles and direct OCI Edge sync.

Builds tiered WebP (640w / 1280w / 2560w), download JPEGs, faststart MP4 videos,
1200x630 OpenGraph cover cards, and a self-contained manifest.json under
``DATA_DIR/shares/{token}/`` so galleries load with sub-50ms edge caching and
100% uptime directly on OCI without touching original photo libraries.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

import numpy as np
from PIL import Image, ImageOps

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.db.queries.edits_cloud import get_active_edit_stack

logger = logging.getLogger(__name__)

_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{3,128}$")
_SAFE_OCI_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+(@[A-Za-z0-9._:-]+)?$")
_SAFE_POSIX_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")
_SLUGS_INDEX_FILENAME = "_slugs.json"
_SLUGS_LOCK_FILENAME = ".slugs.lock"
_AUTH_METADATA_FILENAME = ".auth.json"
_PENDING_REVOCATIONS_FILENAME = ".pending_revocations.json"
_PENDING_REVOCATIONS_LOCK_FILENAME = ".pending_revocations.lock"

OG_WIDTH = 1200
OG_HEIGHT = 630


def _sanitize_stem(stem: str) -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (stem or "").strip()).strip(" ._")
    return cleaned[:140] or "photo"


def _write_bytes_atomic_local(target: Path, data: bytes, *, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".tmp.{target.name}.{os.getpid()}.{threading.get_ident()}.",
        dir=str(target.parent),
    )
    try:
        if mode is not None:
            os.chmod(tmp_name, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
        if mode is not None:
            os.chmod(target, mode)
    except Exception:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        raise


def _write_secret_bytes_atomic(target: Path, data: bytes) -> None:
    _write_bytes_atomic_local(target, data, mode=stat.S_IRUSR | stat.S_IWUSR)


def validate_oci_host(raw_host: str) -> str:
    """Strictly validate an SSH/rsync destination host against option injection and shell metachars."""
    if not isinstance(raw_host, str) or not raw_host:
        raise ValueError("OCI host must not be empty")
    if raw_host != raw_host.strip() or any(ch.isspace() for ch in raw_host):
        raise ValueError("OCI host must not contain whitespace")
    if raw_host.startswith("-"):
        raise ValueError("OCI host must not start with '-'")
    if not _SAFE_OCI_HOST_RE.fullmatch(raw_host):
        raise ValueError(f"OCI host contains unsafe characters: {raw_host!r}")
    if "@" in raw_host:
        user_part, host_part = raw_host.split("@", 1)
        if not user_part or not host_part or user_part.startswith("-") or host_part.startswith("-"):
            raise ValueError(f"Invalid OCI user@host specification: {raw_host!r}")
    return raw_host


def validate_oci_shares_dir(raw_dir: str) -> str:
    """Strictly validate a remote OCI shares directory as an absolute safe POSIX path."""
    if not isinstance(raw_dir, str) or not raw_dir:
        raise ValueError("OCI shares directory must not be empty")
    if "\x00" in raw_dir or any(ch.isspace() for ch in raw_dir):
        raise ValueError("OCI shares directory must not contain whitespace or NUL bytes")
    if not raw_dir.startswith("/") or not _SAFE_POSIX_PATH_RE.fullmatch(raw_dir):
        raise ValueError(f"OCI shares directory must be an absolute safe POSIX path: {raw_dir!r}")
    posix = PurePosixPath(raw_dir)
    if ".." in posix.parts or len(posix.parts) < 2:
        raise ValueError(f"OCI shares directory must not be root or contain '..': {raw_dir!r}")
    return raw_dir.rstrip("/")


def validate_oci_ssh_key(raw_key: str) -> str:
    """Validate an SSH identity file path against option injection and control characters."""
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise ValueError("OCI SSH key path must not be empty")
    if "\x00" in raw_key or "\n" in raw_key or "\r" in raw_key:
        raise ValueError("OCI SSH key path contains invalid control characters")
    cleaned = raw_key.strip()
    if cleaned.startswith("-"):
        raise ValueError("OCI SSH key path must not start with '-'")
    expanded = str(Path(cleaned).expanduser())
    if expanded.startswith("-"):
        raise ValueError("Expanded OCI SSH key path must not start with '-'")
    return expanded


@dataclass(frozen=True, slots=True)
class OciEdgeConfig:
    public_origin: str | None
    oci_host: str | None
    oci_shares_dir: str
    oci_ssh_key: str | None

    @property
    def is_push_configured(self) -> bool:
        if not self.oci_host or not self.oci_shares_dir:
            return False
        try:
            validate_oci_host(self.oci_host)
            validate_oci_shares_dir(self.oci_shares_dir)
            if self.oci_ssh_key:
                validate_oci_ssh_key(self.oci_ssh_key)
        except ValueError:
            return False
        return True


def get_oci_edge_config(db: Database | None = None) -> OciEdgeConfig:
    """Resolve OCI edge publishing config strictly from MIRRORMERE_OCI_* env vars.

    Never reads SSH host, remote directory, or SSH key paths from mutable SQLite app_settings.
    """
    env_origin = os.environ.get("MIRRORMERE_PUBLIC_ORIGIN", "").strip().rstrip("/") or None
    raw_host = os.environ.get("MIRRORMERE_OCI_HOST", "").strip()
    raw_dir = os.environ.get("MIRRORMERE_OCI_SHARES_DIR", "").strip()
    raw_key = os.environ.get("MIRRORMERE_OCI_SSH_KEY", "").strip()

    db_origin: str | None = None
    if db is not None:
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            raw_o = settings_q.get_setting(rconn, "share_public_origin")
            if isinstance(raw_o, str) and raw_o.strip():
                db_origin = raw_o.strip().rstrip("/")

    oci_host: str | None = None
    if raw_host:
        try:
            oci_host = validate_oci_host(raw_host)
        except ValueError as exc:
            logger.warning("Ignoring invalid MIRRORMERE_OCI_HOST: %s", exc)
            oci_host = None

    oci_shares_dir = "/opt/mirrormere-edge/shares"
    if raw_dir:
        try:
            oci_shares_dir = validate_oci_shares_dir(raw_dir)
        except ValueError as exc:
            logger.warning("Ignoring invalid MIRRORMERE_OCI_SHARES_DIR: %s", exc)
            oci_shares_dir = ""
            oci_host = None

    oci_ssh_key: str | None = None
    if raw_key:
        try:
            oci_ssh_key = validate_oci_ssh_key(raw_key)
        except ValueError as exc:
            logger.warning("Ignoring invalid MIRRORMERE_OCI_SSH_KEY: %s", exc)
            oci_ssh_key = None
            oci_host = None

    return OciEdgeConfig(
        public_origin=env_origin or db_origin,
        oci_host=oci_host,
        oci_shares_dir=oci_shares_dir,
        oci_ssh_key=oci_ssh_key,
    )


def _compute_dominant_hex(rgb_u8: np.ndarray) -> str:
    """Compute a pleasant muted dominant placeholder hex color for zero-flash gallery loading."""
    try:
        try:
            import cv2

            small = cv2.resize(rgb_u8, (16, 16), interpolation=cv2.INTER_AREA)
            mean_rgb = small.reshape(-1, 3).mean(axis=0)
        except ImportError:
            small_im = Image.fromarray(rgb_u8).resize((16, 16), Image.Resampling.BILINEAR)
            mean_rgb = np.asarray(small_im, dtype=np.float32).reshape(-1, 3).mean(axis=0)
        # Keep placeholder gently muted so it blends smoothly into gallery tiles
        r, g, b = (int(max(12, min(230, round(float(c))))) for c in mean_rgb)
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return "#1c2030"


def _make_og_cover_jpeg(rgb_u8: np.ndarray) -> bytes:
    """Render a crisp 1200x630 center-cropped JPEG for OpenGraph / iMessage / WhatsApp cards."""
    from mirrormere.worker.handlers.share_renderer import _encode_stripped_rgb

    h, w = int(rgb_u8.shape[0]), int(rgb_u8.shape[1])
    if h <= 0 or w <= 0:
        canvas = np.full((OG_HEIGHT, OG_WIDTH, 3), 24, dtype=np.uint8)
        return _encode_stripped_rgb(canvas, "jpeg", 86)

    target_ratio = OG_WIDTH / OG_HEIGHT
    src_ratio = w / h
    if src_ratio > target_ratio:
        # Wider than 1.905: crop left/right symmetrically
        crop_w = max(1, int(round(h * target_ratio)))
        x0 = max(0, (w - crop_w) // 2)
        cropped = rgb_u8[:, x0 : x0 + crop_w]
    else:
        # Taller than 1.905: bias slightly upward (35% from top) to preserve portraits/heads
        crop_h = max(1, int(round(w / target_ratio)))
        y0 = max(0, min(h - crop_h, int(round((h - crop_h) * 0.35))))
        cropped = rgb_u8[y0 : y0 + crop_h, :]

    try:
        import cv2

        interp = cv2.INTER_AREA if cropped.shape[1] >= OG_WIDTH else cv2.INTER_CUBIC
        resized = cv2.resize(cropped, (OG_WIDTH, OG_HEIGHT), interpolation=interp)
    except ImportError:
        resized_im = Image.fromarray(cropped).resize((OG_WIDTH, OG_HEIGHT), Image.Resampling.LANCZOS)
        resized = np.asarray(resized_im, dtype=np.uint8)
    return _encode_stripped_rgb(np.ascontiguousarray(resized, dtype=np.uint8), "jpeg", 86)


def _format_exif_summary(asset_row: dict[str, Any]) -> dict[str, str] | None:
    """Build a clean viewer-friendly EXIF dict (only attached when strip_metadata=False)."""
    out: dict[str, str] = {}
    make = str(asset_row.get("camera_make") or "").strip()
    model = str(asset_row.get("camera_model") or "").strip()
    if model:
        if make and not model.lower().startswith(make.lower()):
            out["camera"] = f"{make} {model}"
        else:
            out["camera"] = model
    elif make:
        out["camera"] = make

    lens = str(asset_row.get("lens_model") or "").strip()
    if lens:
        out["lens"] = lens

    focal = asset_row.get("focal_length_mm")
    if focal is not None:
        try:
            fval = float(focal)
            if fval > 0:
                out["focal"] = f"{int(round(fval))}mm" if abs(fval - round(fval)) < 0.05 else f"{fval:.1f}mm"
        except (TypeError, ValueError):
            pass

    ap = asset_row.get("aperture_fnumber")
    if ap is not None:
        try:
            aval = float(ap)
            if aval > 0:
                out["aperture"] = f"f/{aval:.1f}" if aval < 10 else f"f/{int(round(aval))}"
        except (TypeError, ValueError):
            pass

    shutter = str(asset_row.get("shutter_display") or "").strip()
    if shutter:
        out["shutter"] = shutter

    iso = asset_row.get("iso")
    if iso is not None:
        try:
            ival = int(iso)
            if ival > 0:
                out["iso"] = f"ISO {ival}"
        except (TypeError, ValueError):
            pass

    return out or None


def _format_date_range(items: list[dict[str, Any]]) -> str | None:
    """Format a human-friendly album date range like 'Nov 14, 2026' or 'Nov 14 – 16, 2026'."""
    dates: list[datetime] = []
    for item in items:
        raw = str(item.get("captured_at") or "").strip()
        if not raw:
            continue
        parsed = sharing_q.parse_utc_iso(raw)
        if parsed is not None:
            dates.append(parsed)
    if not dates:
        return None
    dates.sort()
    first, last = dates[0], dates[-1]
    if first.year == last.year and first.month == last.month and first.day == last.day:
        return first.strftime("%b %-d, %Y")
    if first.year == last.year and first.month == last.month:
        return f"{first.strftime('%b %-d')} – {last.day}, {first.year}"
    if first.year == last.year:
        return f"{first.strftime('%b %-d')} – {last.strftime('%b %-d')}, {first.year}"
    return f"{first.strftime('%b %-d, %Y')} – {last.strftime('%b %-d, %Y')}"


def _extract_video_poster_rgb(
    orig_path: Path,
    config: BootstrapConfig,
    asset_id: int,
    db: Database,
) -> np.ndarray:
    """Extract a clean RGB poster frame for a video, preferring existing proxies or ffmpeg."""
    from mirrormere.worker.handlers.share_renderer import _decode_rgb_readonly

    # 1. Try existing pre-rendered loupe/grid proxy first (instant!)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            "SELECT tier, rel_path FROM asset_proxies WHERE asset_id = ?",
            (int(asset_id),),
        ).fetchall()
    by_tier = {str(r["tier"]): str(r["rel_path"]) for r in rows}
    proxies_root = config.proxies_dir.expanduser().resolve()
    for tier in ("loupe_2560", "grid_640", "vlm_1024", "micro_320"):
        rel = by_tier.get(tier)
        if rel:
            cand = (proxies_root / rel).resolve()
            if cand.is_relative_to(proxies_root) and cand.is_file():
                with contextlib.suppress(Exception):
                    return _decode_rgb_readonly(cand)

    # 2. Fall back to ffmpeg frame extraction
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin and orig_path.is_file():
        for seek_sec in ("0.5", "0.0"):
            try:
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        seek_sec,
                        "-i",
                        str(orig_path),
                        "-frames:v",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "-",
                    ],
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    with Image.open(io.BytesIO(proc.stdout)) as im:
                        oriented = ImageOps.exif_transpose(im).convert("RGB")
                        return np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8))
            except Exception:
                continue

    # 3. Safe dark fallback poster
    return np.full((720, 1280, 3), 20, dtype=np.uint8)


def _prepare_web_video(
    orig_path: Path,
    dest_mp4: Path,
    *,
    size_preset: str,
    strip_metadata: bool,
) -> bool:
    """Create a browser-playable faststart MP4 copy for shared gallery streaming."""
    dest_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_mp4.parent / f".tmp.{dest_mp4.name}.{os.getpid()}"
    ffmpeg_bin = shutil.which("ffmpeg")

    if ffmpeg_bin and orig_path.is_file():
        max_h = 1080 if size_preset in ("compact", "2k") else 2160
        is_mp4 = orig_path.suffix.lower() in (".mp4", ".m4v")
        try:
            cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(orig_path)]
            if strip_metadata:
                cmd.extend(["-map_metadata", "-1"])
            if is_mp4 and size_preset == "original":
                cmd.extend(["-c", "copy", "-movflags", "+faststart", str(tmp_path)])
            else:
                vf = f"scale=-2:'min({max_h},ih)':force_original_aspect_ratio=decrease"
                cmd.extend(
                    [
                        "-vf",
                        vf,
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "22",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-movflags",
                        "+faststart",
                        str(tmp_path),
                    ]
                )
            proc = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, dest_mp4)
                return True
        except Exception as exc:
            logger.warning("ffmpeg share video encode failed for %s: %s", orig_path.name, exc)
        finally:
            if tmp_path.exists():
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    # Fallback: direct read-only copy if already MP4
    if orig_path.is_file() and orig_path.suffix.lower() in (".mp4", ".m4v"):
        _write_bytes_atomic_local(dest_mp4, orig_path.read_bytes())
        return True
    return False


def _render_single_bundle_asset(
    db: Database,
    config: BootstrapConfig,
    asset_row: dict[str, Any],
    *,
    bundle_dir: Path,
    strip_metadata: bool,
    bake_edits: bool,
    size_preset: str,
) -> tuple[dict[str, Any], np.ndarray | None]:
    """Render tiered WebP + download asset for one album item in a single decode pass."""
    from mirrormere.worker.handlers.edit_renderer import (
        _load_fullres_rgb_readonly,
        apply_parametric_recipe_fullres,
    )
    from mirrormere.worker.handlers.share_renderer import (
        SHARE_SIZE_PRESETS,
        _decode_rgb_readonly,
        _encode_stripped_rgb,
        _encode_with_preserved_exif,
        _extract_safe_exif_bytes_readonly,
        _resize_long_edge,
        _write_bytes_atomic,
    )

    aid = int(asset_row["id"])
    media_type = str(asset_row.get("media_type") or "photo")
    stem = _sanitize_stem(str(asset_row.get("stem") or f"photo_{aid}"))

    with db.read_conn() as rconn:
        src_row = rconn.execute(
            """
            SELECT a.rel_path, a.is_raw, a.active_variant_id, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ? AND a.status = 'active'
            """,
            (aid,),
        ).fetchone()
        if src_row is None:
            raise FileNotFoundError(f"Asset {aid} not found")

        variant_row = None
        if bake_edits and media_type != "video":
            if src_row["active_variant_id"] is not None:
                variant_row = rconn.execute(
                    "SELECT rel_path, variant_type FROM asset_variants WHERE id = ? AND status = 'accepted'",
                    (int(src_row["active_variant_id"]),),
                ).fetchone()
            if variant_row is None:
                variant_row = rconn.execute(
                    """
                    SELECT rel_path, variant_type
                    FROM asset_variants
                    WHERE asset_id = ? AND is_active = 1 AND status = 'accepted'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                    """,
                    (aid,),
                ).fetchone()
        active_stack = get_active_edit_stack(rconn, aid) if (bake_edits and media_type != "video") else None

    root_path = Path(str(src_row["root_path"])).expanduser().resolve()
    orig_path = (root_path / str(src_row["rel_path"])).resolve()
    if not orig_path.is_relative_to(root_path) or not orig_path.is_file():
        raise FileNotFoundError(f"Original file not found on disk for asset {aid}")

    is_raw = bool(src_row["is_raw"])
    m_dir = bundle_dir / "m"
    d_dir = bundle_dir / "d"
    v_dir = bundle_dir / "v"

    if media_type == "video":
        poster_rgb = _extract_video_poster_rgb(orig_path, config, aid, db)
        dominant = _compute_dominant_hex(poster_rgb)

        w640 = _encode_stripped_rgb(_resize_long_edge(poster_rgb, 640), "webp", 84)
        w1280 = _encode_stripped_rgb(_resize_long_edge(poster_rgb, 1280), "webp", 85)
        w2560 = _encode_stripped_rgb(_resize_long_edge(poster_rgb, 2560), "webp", 88)
        _write_bytes_atomic(m_dir / f"{aid}_640.webp", w640)
        _write_bytes_atomic(m_dir / f"{aid}_1280.webp", w1280)
        _write_bytes_atomic(m_dir / f"{aid}_2560.webp", w2560)

        video_dest = v_dir / f"{aid}.mp4"
        video_ready = _prepare_web_video(
            orig_path,
            video_dest,
            size_preset=size_preset,
            strip_metadata=strip_metadata,
        )
        dl_dest = d_dir / f"{aid}.mp4"
        if video_ready:
            d_dir.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                if dl_dest.exists():
                    dl_dest.unlink()
            try:
                os.link(video_dest, dl_dest)
            except OSError:
                shutil.copy2(video_dest, dl_dest)
            byte_size = int(dl_dest.stat().st_size)
            dl_ext = "mp4"
            dl_mime = "video/mp4"
        else:
            # Fallback to poster JPEG if video couldn't be encoded
            dl_bytes = _encode_stripped_rgb(_resize_long_edge(poster_rgb, 2048), "jpeg", 90)
            _write_bytes_atomic(d_dir / f"{aid}.jpg", dl_bytes)
            byte_size = len(dl_bytes)
            dl_ext = "jpg"
            dl_mime = "image/jpeg"

        h, w = int(poster_rgb.shape[0]), int(poster_rgb.shape[1])
        aspect = round(w / h, 4) if h > 0 else 1.7778
        dur_ms = asset_row.get("duration_ms")
        dur_sec = round(float(dur_ms) / 1000.0, 1) if dur_ms else None

        item_meta = {
            "id": aid,
            "media_type": "video" if video_ready else "photo",
            "width": w,
            "height": h,
            "aspect_ratio": aspect,
            "duration_sec": dur_sec,
            "captured_at": str(asset_row.get("captured_at_utc") or ""),
            "caption": str(asset_row.get("user_caption") or "").strip(),
            "dominant_color": dominant,
            "filename": f"{stem}.{dl_ext}",
            "dl_rel": f"d/{aid}.{dl_ext}",
            "dl_mime": dl_mime,
            "video_rel": f"v/{aid}.mp4" if video_ready else None,
            "byte_size": byte_size,
            "exif": None if strip_metadata else _format_exif_summary(asset_row),
        }
        return item_meta, poster_rgb

    # Photo path: single full-res decode -> all tiers + download copy
    used_rendered_export_variant = False
    rgb_u8: np.ndarray | None = None
    if bake_edits and variant_row is not None and variant_row["rel_path"]:
        variants_root = config.variants_dir.expanduser().resolve()
        candidate_var = (variants_root / str(variant_row["rel_path"])).resolve()
        if candidate_var.is_relative_to(variants_root) and candidate_var.is_file():
            rgb_u8 = _decode_rgb_readonly(candidate_var)
            used_rendered_export_variant = str(variant_row["variant_type"]) == "rendered_export"

    if rgb_u8 is None:
        rgb_u8 = _load_fullres_rgb_readonly(
            db,
            config,
            asset_id=aid,
            src_path=orig_path,
            media_type=media_type,
            is_raw=is_raw,
        )

    if bake_edits and active_stack is not None and not used_rendered_export_variant:
        rgb_u8 = apply_parametric_recipe_fullres(
            rgb_u8,
            active_stack.recipe,
            asset_id=aid,
            config=config,
        )

    dominant = _compute_dominant_hex(rgb_u8)

    # Download copy respects size_preset & strip_metadata
    dl_rgb = _resize_long_edge(rgb_u8, SHARE_SIZE_PRESETS[size_preset])  # type: ignore[index]
    dl_h, dl_w = int(dl_rgb.shape[0]), int(dl_rgb.shape[1])
    if strip_metadata:
        dl_bytes = _encode_stripped_rgb(dl_rgb, "jpeg", 92)
    else:
        exif_bytes = (
            _extract_safe_exif_bytes_readonly(orig_path)
            if media_type == "photo" and not is_raw
            else None
        )
        dl_bytes = _encode_with_preserved_exif(dl_rgb, "jpeg", 92, exif_bytes)
    _write_bytes_atomic(d_dir / f"{aid}.jpg", dl_bytes)

    # Display WebP tiers (always stripped, crisp progressive sizing)
    w2560_rgb = _resize_long_edge(rgb_u8, 2560)
    w1280_rgb = _resize_long_edge(w2560_rgb, 1280)
    w640_rgb = _resize_long_edge(w1280_rgb, 640)
    _write_bytes_atomic(m_dir / f"{aid}_2560.webp", _encode_stripped_rgb(w2560_rgb, "webp", 88))
    _write_bytes_atomic(m_dir / f"{aid}_1280.webp", _encode_stripped_rgb(w1280_rgb, "webp", 85))
    _write_bytes_atomic(m_dir / f"{aid}_640.webp", _encode_stripped_rgb(w640_rgb, "webp", 84))

    aspect = round(dl_w / dl_h, 4) if dl_h > 0 else 1.5
    item_meta = {
        "id": aid,
        "media_type": "photo",
        "width": dl_w,
        "height": dl_h,
        "aspect_ratio": aspect,
        "duration_sec": None,
        "captured_at": str(asset_row.get("captured_at_utc") or ""),
        "caption": str(asset_row.get("user_caption") or "").strip(),
        "dominant_color": dominant,
        "filename": f"{stem}.jpg",
        "dl_rel": f"d/{aid}.jpg",
        "dl_mime": "image/jpeg",
        "video_rel": None,
        "byte_size": len(dl_bytes),
        "exif": None if strip_metadata else _format_exif_summary(asset_row),
    }
    return item_meta, w1280_rgb


def _pick_auto_cover_asset_id(
    link: dict[str, Any],
    asset_rows: list[dict[str, Any]],
) -> int | None:
    if not asset_rows:
        return None
    explicit = link.get("cover_asset_id")
    valid_ids = {int(r["id"]) for r in asset_rows}
    if explicit is not None and int(explicit) in valid_ids:
        return int(explicit)

    # Prefer highest rated / favorited / sharpest photo for editorial hero impact
    photos = [r for r in asset_rows if str(r.get("media_type") or "photo") != "video"]
    pool = photos or asset_rows
    best = max(
        pool,
        key=lambda r: (
            int(r.get("rating") or 0),
            int(r.get("is_favorite") or 0),
            float(r.get("sharpness_score") or 0.0),
            -int(r.get("position") or 0),
        ),
    )
    return int(best["id"])


@contextlib.contextmanager
def _exclusive_file_lock(lock_path: Path):
    """Acquire an advisory POSIX exclusive file lock around JSON index read-modify-writes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _update_slugs_index(shares_dir: Path, *, slug: str | None, token: str, remove: bool = False) -> None:
    if not remove and not slug:
        return
    shares_dir.mkdir(parents=True, exist_ok=True)
    idx_path = shares_dir / _SLUGS_INDEX_FILENAME
    lock_path = shares_dir / _SLUGS_LOCK_FILENAME
    with _exclusive_file_lock(lock_path):
        mapping: dict[str, str] = {}
        if idx_path.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                parsed = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    mapping = {str(k): str(v) for k, v in parsed.items()}
        if remove:
            if slug:
                mapping.pop(slug.strip().lower(), None)
            stale_keys = [k for k, v in mapping.items() if v == token]
            for k in stale_keys:
                mapping.pop(k, None)
        else:
            assert slug is not None
            clean_slug = slug.strip().lower()
            stale_keys = [k for k, v in mapping.items() if v == token and k != clean_slug]
            for k in stale_keys:
                mapping.pop(k, None)
            mapping[clean_slug] = token
        _write_bytes_atomic_local(
            idx_path,
            json.dumps(mapping, indent=2, sort_keys=True).encode("utf-8"),
        )


def record_pending_edge_revocation(
    shares_dir: Path,
    *,
    link_id: int,
    token: str,
    slug: str | None,
    error: str,
) -> dict[str, Any]:
    """Durably persist a failed OCI revocation so it can be retried until confirmed synced."""
    root = shares_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    pending_path = root / _PENDING_REVOCATIONS_FILENAME
    lock_path = root / _PENDING_REVOCATIONS_LOCK_FILENAME
    now_iso = sharing_q.utc_now_iso()
    with _exclusive_file_lock(lock_path):
        entries: dict[str, dict[str, Any]] = {}
        if pending_path.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                parsed = json.loads(pending_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    entries = {str(k): dict(v) for k, v in parsed.items() if isinstance(v, dict)}
        prev = entries.get(token, {})
        record = {
            "link_id": int(link_id),
            "token": token,
            "slug": slug,
            "error": str(error)[:240],
            "first_failed_at": str(prev.get("first_failed_at") or now_iso),
            "last_attempt_at": now_iso,
            "attempts": int(prev.get("attempts") or 0) + 1,
        }
        entries[token] = record
        _write_secret_bytes_atomic(
            pending_path,
            json.dumps(entries, indent=2, sort_keys=True).encode("utf-8"),
        )
        return record


def clear_pending_edge_revocation(shares_dir: Path, token: str) -> bool:
    """Remove a token from the durable pending OCI revocations file once confirmed synced."""
    root = shares_dir.expanduser().resolve()
    pending_path = root / _PENDING_REVOCATIONS_FILENAME
    if not pending_path.is_file():
        return False
    lock_path = root / _PENDING_REVOCATIONS_LOCK_FILENAME
    with _exclusive_file_lock(lock_path):
        entries: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(OSError, json.JSONDecodeError):
            parsed = json.loads(pending_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                entries = {str(k): dict(v) for k, v in parsed.items() if isinstance(v, dict)}
        if token not in entries:
            return False
        entries.pop(token, None)
        _write_secret_bytes_atomic(
            pending_path,
            json.dumps(entries, indent=2, sort_keys=True).encode("utf-8"),
        )
        return True


def list_pending_edge_revocations(shares_dir: Path) -> list[dict[str, Any]]:
    """List all durably persisted pending OCI edge revocations."""
    root = shares_dir.expanduser().resolve()
    pending_path = root / _PENDING_REVOCATIONS_FILENAME
    if not pending_path.is_file():
        return []
    lock_path = root / _PENDING_REVOCATIONS_LOCK_FILENAME
    with _exclusive_file_lock(lock_path):
        try:
            parsed = json.loads(pending_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(parsed, dict):
            return []
        return [dict(v) for v in parsed.values() if isinstance(v, dict)]


def retry_pending_edge_revocations(
    db: Database,
    config: BootstrapConfig,
    *,
    edge_cfg: OciEdgeConfig | None = None,
    publisher: Callable[[BootstrapConfig, str], tuple[bool, str] | bool] | None = None,
) -> dict[str, Any]:
    """Retry all pending OCI revocations from durable disk markers and SQLite state."""
    shares_dir = config.shares_dir.expanduser().resolve()
    pending_by_token: dict[str, dict[str, Any]] = {}

    for entry in list_pending_edge_revocations(shares_dir):
        tok = str(entry.get("token") or "").strip()
        if tok and _SAFE_TOKEN_RE.fullmatch(tok):
            pending_by_token[tok] = {
                "link_id": entry.get("link_id"),
                "token": tok,
                "slug": entry.get("slug"),
            }

    with contextlib.suppress(Exception), db.read_conn() as rconn:
        for row in sharing_q.list_pending_revoke_shared_links(rconn):
            tok = str(row["token"])
            pending_by_token.setdefault(
                tok,
                {
                    "link_id": int(row["id"]),
                    "token": tok,
                    "slug": row.get("slug"),
                },
            )

    resolved_cfg = edge_cfg if edge_cfg is not None else get_oci_edge_config(db)
    attempted = 0
    succeeded = 0
    failed = 0
    still_pending: list[str] = []

    for tok, info in pending_by_token.items():
        attempted += 1
        link_id_raw = info.get("link_id")
        slug = info.get("slug")
        mark_bundle_revoked_locally(config, token=tok, slug=slug)

        ok = False
        msg = "OCI Edge push not configured"
        try:
            if publisher is not None:
                res = publisher(config, tok)
                if isinstance(res, tuple) and len(res) == 2:
                    ok, msg = bool(res[0]), str(res[1])
                else:
                    ok, msg = bool(res), "Synced via edge publisher hook"
            elif resolved_cfg.is_push_configured:
                ok, msg = sync_share_bundle_to_oci(config, token=tok, edge_cfg=resolved_cfg)
        except Exception as exc:
            ok = False
            msg = str(exc) or exc.__class__.__name__

        if ok:
            succeeded += 1
            clear_pending_edge_revocation(shares_dir, tok)
            if link_id_raw is not None:
                with contextlib.suppress(Exception), db.write_tx() as wconn:
                    sharing_q.update_shared_link_edge_state(
                        wconn,
                        int(link_id_raw),
                        edge_status="synced",
                        edge_synced_at=sharing_q.utc_now_iso(),
                        edge_error=None,
                    )
        else:
            failed += 1
            still_pending.append(tok)
            record_pending_edge_revocation(
                shares_dir,
                link_id=int(link_id_raw) if link_id_raw is not None else 0,
                token=tok,
                slug=slug,
                error=msg,
            )
            if link_id_raw is not None:
                with contextlib.suppress(Exception), db.write_tx() as wconn:
                    sharing_q.update_shared_link_edge_state(
                        wconn,
                        int(link_id_raw),
                        edge_status="error",
                        edge_error=f"pending_revoke: {msg[:200]}",
                    )

    return {
        "attempted": attempted,
        "succeeded": succeeded,
        "failed": failed,
        "pending_tokens": still_pending,
    }


def build_share_bundle(
    db: Database,
    config: BootstrapConfig,
    link_id: int,
) -> dict[str, Any]:
    """Pre-render a complete, immutable edge bundle for a shared link under DATA_DIR/shares/{token}/."""
    with db.read_conn() as rconn:
        link = sharing_q.get_shared_link_by_id(rconn, link_id)
        if link is None:
            raise ValueError(f"Shared link {link_id} not found")
        asset_rows = sharing_q.list_shared_link_assets(rconn, link_id)

    token = str(link["token"])
    shares_dir = config.shares_dir.expanduser().resolve()
    bundle_dir = (shares_dir / token).resolve()
    if not bundle_dir.is_relative_to(shares_dir):
        raise ValueError("Invalid share token path")
    bundle_dir.mkdir(parents=True, exist_ok=True)

    cover_asset_id = _pick_auto_cover_asset_id(link, asset_rows)
    strip_metadata = bool(link["strip_metadata"])
    bake_edits = bool(link["bake_edits"])
    size_preset = str(link["size_preset"])

    workers = min(4, max(1, os.cpu_count() or 2), max(1, len(asset_rows)))
    rendered_map: dict[int, tuple[dict[str, Any], np.ndarray | None]] = {}

    if workers == 1 or len(asset_rows) <= 1:
        for row in asset_rows:
            aid = int(row["id"])
            rendered_map[aid] = _render_single_bundle_asset(
                db,
                config,
                row,
                bundle_dir=bundle_dir,
                strip_metadata=strip_metadata,
                bake_edits=bake_edits,
                size_preset=size_preset,
            )
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(
                    _render_single_bundle_asset,
                    db,
                    config,
                    row,
                    bundle_dir=bundle_dir,
                    strip_metadata=strip_metadata,
                    bake_edits=bake_edits,
                    size_preset=size_preset,
                ): int(row["id"])
                for row in asset_rows
            }
            for fut in concurrent.futures.as_completed(futs):
                aid = futs[fut]
                rendered_map[aid] = fut.result()

    items: list[dict[str, Any]] = []
    cover_rgb: np.ndarray | None = None
    for row in asset_rows:
        aid = int(row["id"])
        meta, preview_rgb = rendered_map[aid]
        items.append(meta)
        if aid == cover_asset_id or cover_rgb is None and preview_rgb is not None:
            cover_rgb = preview_rgb

    if cover_rgb is not None:
        og_bytes = _make_og_cover_jpeg(cover_rgb)
        _write_bytes_atomic_local(bundle_dir / "og_cover.jpg", og_bytes)

    # Store password_hash strictly in 0600 sibling .auth.json, NEVER inside world-readable manifest.json
    auth_path = bundle_dir / _AUTH_METADATA_FILENAME
    password_hash = link.get("password_hash")
    if password_hash:
        auth_payload = {
            "schema_version": 1,
            "token": token,
            "password_hash": str(password_hash),
        }
        _write_secret_bytes_atomic(
            auth_path,
            json.dumps(auth_payload, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    elif auth_path.exists():
        with contextlib.suppress(OSError):
            auth_path.unlink()

    bundle_version = str(link.get("bundle_version") or sharing_q.utc_now_iso().replace(":", ""))
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "id": int(link["id"]),
        "token": token,
        "slug": link.get("slug"),
        "title": str(link["title"]),
        "description": link.get("description"),
        "theme": str(link.get("theme") or "obsidian"),
        "status": str(link["status"]),
        "strip_metadata": strip_metadata,
        "bake_edits": bake_edits,
        "size_preset": size_preset,
        "allow_download": bool(link["allow_download"]),
        "allow_favorites": bool(link.get("allow_favorites", True)),
        "has_password": bool(link["has_password"]),
        "expires_at": link.get("expires_at"),
        "created_at": str(link["created_at"]),
        "revoked_at": link.get("revoked_at"),
        "bundle_version": bundle_version,
        "cover_asset_id": cover_asset_id,
        "date_range": _format_date_range(items),
        "asset_count": len(items),
        "items": items,
    }
    _write_bytes_atomic_local(
        bundle_dir / "manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    _update_slugs_index(shares_dir, slug=link.get("slug"), token=token, remove=False)
    return manifest


def mark_bundle_revoked_locally(
    config: BootstrapConfig,
    *,
    token: str,
    slug: str | None = None,
) -> Path | None:
    """Purge media & auth files from local bundle, remove revoked slug, and mark manifest.json as revoked."""
    if not _SAFE_TOKEN_RE.fullmatch(token.strip()):
        return None
    shares_dir = config.shares_dir.expanduser().resolve()
    bundle_dir = (shares_dir / token).resolve()
    if not bundle_dir.is_relative_to(shares_dir):
        return None

    existing_slug: str | None = None
    existing_manifest: dict[str, Any] | None = None
    manifest_path = bundle_dir / "manifest.json"
    if bundle_dir.is_dir() and manifest_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                existing_manifest = parsed
                raw_slug = parsed.get("slug")
                if isinstance(raw_slug, str) and raw_slug.strip():
                    existing_slug = raw_slug.strip()

    if shares_dir.is_dir():
        _update_slugs_index(
            shares_dir,
            slug=slug or existing_slug,
            token=token,
            remove=True,
        )

    if not bundle_dir.is_dir():
        return None

    for sub in ("m", "d", "v"):
        sub_path = bundle_dir / sub
        if sub_path.is_dir():
            shutil.rmtree(sub_path, ignore_errors=True)
    for fname in ("og_cover.jpg", _AUTH_METADATA_FILENAME):
        fpath = bundle_dir / fname
        if fpath.is_file():
            with contextlib.suppress(OSError):
                fpath.unlink()

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "token": token,
        "slug": slug or existing_slug,
        "status": "revoked",
        "revoked_at": sharing_q.utc_now_iso(),
        "items": [],
    }
    if existing_manifest is not None:
        manifest = {
            **existing_manifest,
            "status": "revoked",
            "revoked_at": sharing_q.utc_now_iso(),
            "items": [],
        }
        manifest.pop("password_hash", None)

    _write_bytes_atomic_local(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return bundle_dir


def resolve_edge_bundle_dir(shares_dir: Path, token_or_slug: str) -> Path | None:
    """Safely resolve a share bundle directory by token or vanity slug without touching SQLite."""
    cleaned = token_or_slug.strip()
    if not cleaned or not _SAFE_TOKEN_RE.match(cleaned):
        return None
    root = shares_dir.expanduser().resolve()
    if not root.is_dir():
        return None

    # 1. Direct token match
    direct = (root / cleaned).resolve()
    if direct.is_relative_to(root) and (direct / "manifest.json").is_file():
        return direct

    # 2. Vanity slug lookup via _slugs.json
    idx_path = root / _SLUGS_INDEX_FILENAME
    if idx_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            mapping = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(mapping, dict):
                mapped_token = mapping.get(cleaned.lower())
                if isinstance(mapped_token, str) and _SAFE_TOKEN_RE.match(mapped_token):
                    cand = (root / mapped_token).resolve()
                    if cand.is_relative_to(root) and (cand / "manifest.json").is_file():
                        return cand
    return None


def load_edge_manifest(shares_dir: Path, token_or_slug: str) -> tuple[dict[str, Any], Path] | None:
    """Load and normalize an on-disk share bundle manifest + sibling .auth.json (read-only safe)."""
    bundle_dir = resolve_edge_bundle_dir(shares_dir, token_or_slug)
    if bundle_dir is None:
        return None
    manifest_path = bundle_dir / "manifest.json"
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
    except (OSError, json.JSONDecodeError):
        return None

    # Load password_hash from restricted sibling .auth.json (fallback to legacy manifest field if present)
    auth_path = bundle_dir / _AUTH_METADATA_FILENAME
    if auth_path.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            auth_raw = json.loads(auth_path.read_text(encoding="utf-8"))
            if isinstance(auth_raw, dict) and isinstance(auth_raw.get("password_hash"), str):
                raw["password_hash"] = auth_raw["password_hash"]

    status = str(raw.get("status") or "active")
    if status == "active" and sharing_q.is_timestamp_expired(raw.get("expires_at")):
        raw["status"] = "expired"
    return raw, bundle_dir


def sync_share_bundle_to_oci(
    config: BootstrapConfig,
    *,
    token: str,
    edge_cfg: OciEdgeConfig,
    timeout_sec: int = 120,
) -> tuple[bool, str]:
    """Atomically push a single share bundle (+ _slugs.json) to OCI Edge via staging dir + SSH mv."""
    if not token or not _SAFE_TOKEN_RE.fullmatch(token):
        return False, "Invalid share token"

    if not edge_cfg.oci_host:
        return False, "OCI Edge push host not configured"

    try:
        oci_host = validate_oci_host(edge_cfg.oci_host)
        remote_base = validate_oci_shares_dir(edge_cfg.oci_shares_dir)
        oci_ssh_key = validate_oci_ssh_key(edge_cfg.oci_ssh_key) if edge_cfg.oci_ssh_key else None
    except ValueError as exc:
        return False, f"Invalid OCI configuration: {exc}"

    shares_dir = config.shares_dir.expanduser().resolve()
    bundle_dir = (shares_dir / token).resolve()
    if not bundle_dir.is_relative_to(shares_dir) or not bundle_dir.is_dir():
        return False, f"Local share bundle not found for token {token}"

    rsync_bin = shutil.which("rsync")
    ssh_bin = shutil.which("ssh")
    if not rsync_bin or not ssh_bin:
        return False, "rsync/ssh not installed on host"

    ssh_args = [
        ssh_bin,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if oci_ssh_key:
        ssh_args.extend(["-i", oci_ssh_key])

    pid = os.getpid()
    remote_staging = f"{remote_base}/.tmp.{token}.{pid}"
    remote_bundle = f"{remote_base}/{token}"
    remote_old = f"{remote_base}/.old.{token}.{pid}"
    ssh_cmd_str = shlex.join(ssh_args)

    def _cleanup_remote_staging() -> None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                [
                    *ssh_args,
                    "--",
                    oci_host,
                    f"rm -rf {shlex.quote(remote_staging)}",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

    try:
        # 1. Prepare clean remote staging directory (never mutates live {token}/ during transfer)
        prep_cmd = (
            f"mkdir -p {shlex.quote(remote_base)} && "
            f"rm -rf {shlex.quote(remote_staging)} && "
            f"mkdir -p {shlex.quote(remote_staging)}"
        )
        mk_proc = subprocess.run(
            [*ssh_args, "--", oci_host, prep_cmd],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if mk_proc.returncode != 0:
            err = (mk_proc.stderr or mk_proc.stdout or "SSH staging mkdir failed").strip()
            return False, f"OCI SSH error: {err[:240]}"

        # 2. Rsync public bundle files into remote staging (excluding restricted .auth.json)
        push_proc = subprocess.run(
            [
                rsync_bin,
                "-az",
                "--delete",
                "--exclude",
                _AUTH_METADATA_FILENAME,
                "--chmod=Du=rwx,Dg=rx,Do=rx,Fu=rw,Fg=r,Fo=r",
                "-e",
                ssh_cmd_str,
                "--",
                f"{bundle_dir}/",
                f"{oci_host}:{remote_staging}/",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if push_proc.returncode != 0:
            _cleanup_remote_staging()
            err = (push_proc.stderr or push_proc.stdout or "rsync failed").strip()
            return False, f"OCI rsync error: {err[:240]}"

        # 3. Sync sibling .auth.json (if present) with restricted 0640 perms (never world-readable)
        auth_path = bundle_dir / _AUTH_METADATA_FILENAME
        if auth_path.is_file():
            auth_proc = subprocess.run(
                [
                    rsync_bin,
                    "-az",
                    "--chmod=Fu=rw,Fg=r,Fo=",
                    "-e",
                    ssh_cmd_str,
                    "--",
                    str(auth_path),
                    f"{oci_host}:{remote_staging}/{_AUTH_METADATA_FILENAME}",
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if auth_proc.returncode != 0:
                _cleanup_remote_staging()
                err = (auth_proc.stderr or auth_proc.stdout or "auth rsync failed").strip()
                return False, f"OCI auth rsync error: {err[:240]}"

        # 4. Atomically swap staging -> live {oci_shares_dir}/{token} (with rollback if rename fails)
        q_stage = shlex.quote(remote_staging)
        q_dest = shlex.quote(remote_bundle)
        q_old = shlex.quote(remote_old)
        swap_cmd = (
            f"rm -rf {q_old} && "
            f"(if [ -e {q_dest} ]; then mv {q_dest} {q_old}; fi) && "
            f"(mv {q_stage} {q_dest} || (if [ -e {q_old} ] && [ ! -e {q_dest} ]; then mv {q_old} {q_dest}; fi; exit 1)) && "
            f"rm -rf {q_old}"
        )
        swap_proc = subprocess.run(
            [*ssh_args, "--", oci_host, swap_cmd],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if swap_proc.returncode != 0:
            _cleanup_remote_staging()
            err = (swap_proc.stderr or swap_proc.stdout or "atomic swap failed").strip()
            return False, f"OCI atomic swap error: {err[:240]}"

        # 5. Sync _slugs.json index (rsync defaults to temp-file + rename atomic replace)
        slugs_path = shares_dir / _SLUGS_INDEX_FILENAME
        if slugs_path.is_file():
            slug_proc = subprocess.run(
                [
                    rsync_bin,
                    "-az",
                    "--chmod=Fu=rw,Fg=r,Fo=r",
                    "-e",
                    ssh_cmd_str,
                    "--",
                    str(slugs_path),
                    f"{oci_host}:{remote_base}/{_SLUGS_INDEX_FILENAME}",
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if slug_proc.returncode != 0:
                err = (slug_proc.stderr or slug_proc.stdout or "slugs rsync failed").strip()
                return False, f"OCI slugs sync error: {err[:240]}"

        return True, f"Synced atomically to OCI Edge ({oci_host}:{remote_bundle})"
    except subprocess.TimeoutExpired:
        _cleanup_remote_staging()
        return False, "OCI sync timed out"
    except OSError as exc:
        _cleanup_remote_staging()
        return False, f"OCI sync failed: {exc}"
