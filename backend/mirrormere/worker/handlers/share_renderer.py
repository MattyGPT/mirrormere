"""Privacy-first share image renderer, static HTML album builder, and AWS SigV4 S3/R2 publisher."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import html
import io
import logging
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlparse

import cv2
import httpx
import numpy as np
import pyvips
from PIL import Image, ImageOps

from mirrormere.config import BootstrapConfig, load_bootstrap_config
from mirrormere.db.connection import Database
from mirrormere.db.queries.edits_cloud import get_active_edit_stack
from mirrormere.worker.handlers import gallery_exporter
from mirrormere.worker.handlers.edit_renderer import (
    _load_fullres_rgb_readonly,
    _read_bytes_readonly,
    _vips_to_rgb_u8,
    apply_parametric_recipe_fullres,
    sanitize_filename_stem,
)

logger = logging.getLogger(__name__)

ShareSizePreset = Literal["original", "4k", "2k", "compact"]
ShareOutputFormat = Literal["jpeg", "png", "webp"]

SHARE_SIZE_PRESETS: dict[ShareSizePreset, int | None] = {
    "original": None,
    "4k": 3840,
    "2k": 2048,
    "compact": 1280,
}

_FORMAT_META: dict[ShareOutputFormat, tuple[str, str]] = {
    "jpeg": ("image/jpeg", "jpg"),
    "png": ("image/png", "png"),
    "webp": ("image/webp", "webp"),
}

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify_title(title: str, fallback: str = "album") -> str:
    """Generate a URL- and filesystem-safe lowercase slug from an album title."""
    slug = _SLUG_RE.sub("-", (title or "").strip().lower()).strip("-")
    return slug[:64] or fallback


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".tmp.{target.name}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _decode_rgb_readonly(path: Path) -> np.ndarray:
    """Decode any raster image file strictly O_RDONLY into EXIF-oriented RGB uint8 pixels."""
    raw_bytes = _read_bytes_readonly(path)
    try:
        vimg = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
        return _vips_to_rgb_u8(vimg)
    except Exception as exc:
        logger.debug("pyvips decode failed for %s, falling back to Pillow: %s", path.name, exc)
    with Image.open(io.BytesIO(raw_bytes)) as im:
        oriented = ImageOps.exif_transpose(im).convert("RGB")
        return np.ascontiguousarray(np.asarray(oriented, dtype=np.uint8))


def _resize_long_edge(rgb_u8: np.ndarray, max_long_edge: int | None) -> np.ndarray:
    """Downscale an RGB uint8 image cleanly if its long edge exceeds max_long_edge."""
    if max_long_edge is None:
        return rgb_u8
    h, w = int(rgb_u8.shape[0]), int(rgb_u8.shape[1])
    long_edge = max(h, w)
    if long_edge <= max_long_edge or long_edge <= 0:
        return rgb_u8
    scale = float(max_long_edge) / float(long_edge)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = cv2.resize(rgb_u8, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(resized, dtype=np.uint8)


def _extract_safe_exif_bytes_readonly(src_path: Path) -> bytes | None:
    """Read original EXIF bytes strictly O_RDONLY and normalize Orientation=1 for baked pixels."""
    try:
        raw_bytes = _read_bytes_readonly(src_path)
        with Image.open(io.BytesIO(raw_bytes)) as im:
            exif = im.getexif()
            if not exif:
                return None
            # Pixels are already autorotated via exif_transpose / autorot
            exif[274] = 1
            return exif.tobytes()
    except Exception as exc:
        logger.debug("Unable to read EXIF from %s: %s", src_path.name, exc)
        return None


def _encode_stripped_rgb(
    rgb_u8: np.ndarray,
    output_format: ShareOutputFormat,
    quality: int,
) -> bytes:
    """Encode raw RGB pixels with ZERO EXIF, ZERO GPS, ZERO XMP, ZERO IPTC, ZERO ICC tags."""
    arr = np.ascontiguousarray(rgb_u8, dtype=np.uint8)
    h, w = int(arr.shape[0]), int(arr.shape[1])
    q = max(60, min(100, int(quality)))
    vimg = pyvips.Image.new_from_memory(arr.data, w, h, 3, "uchar")

    if output_format == "jpeg":
        subsample = (
            pyvips.enums.ForeignSubsample.OFF if q >= 90 else pyvips.enums.ForeignSubsample.AUTO
        )
        return bytes(
            vimg.write_to_buffer(
                ".jpg",
                Q=q,
                strip=True,
                subsample_mode=subsample,
                optimize_coding=True,
            )
        )
    if output_format == "png":
        return bytes(vimg.write_to_buffer(".png", compression=6, strip=True))
    if output_format == "webp":
        return bytes(vimg.write_to_buffer(".webp", Q=q, strip=True))
    raise ValueError(f"Unsupported output_format: {output_format!r}")


def _encode_with_preserved_exif(
    rgb_u8: np.ndarray,
    output_format: ShareOutputFormat,
    quality: int,
    exif_bytes: bytes | None,
) -> bytes:
    """Encode RGB pixels preserving EXIF when strip_metadata=False."""
    if not exif_bytes or output_format == "png":
        return _encode_stripped_rgb(rgb_u8, output_format, quality)

    q = max(60, min(100, int(quality)))
    im = Image.fromarray(np.ascontiguousarray(rgb_u8, dtype=np.uint8), mode="RGB")
    buf = io.BytesIO()
    if output_format == "jpeg":
        im.save(buf, format="JPEG", quality=q, optimize=True, exif=exif_bytes)
        return buf.getvalue()
    if output_format == "webp":
        im.save(buf, format="WEBP", quality=q, exif=exif_bytes)
        return buf.getvalue()
    return _encode_stripped_rgb(rgb_u8, output_format, quality)


def render_share_image(
    db: Database,
    asset_id: int,
    *,
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: ShareSizePreset = "2k",
    output_format: ShareOutputFormat = "jpeg",
    config: BootstrapConfig | None = None,
    quality: int = 88,
) -> tuple[bytes, str, str]:
    """Render a clean, privacy-safe share image strictly read-only on original photo libraries.

    Returns ``(image_bytes, mime_type, suggested_filename)``.
    """
    if size_preset not in SHARE_SIZE_PRESETS:
        raise ValueError(f"Invalid size_preset: {size_preset!r}")
    if output_format not in _FORMAT_META:
        raise ValueError(f"Invalid output_format: {output_format!r}")

    cfg = config if config is not None else load_bootstrap_config()

    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id,
                a.rel_path,
                a.filename,
                a.stem,
                a.media_type,
                a.is_raw,
                a.active_variant_id,
                l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ? AND a.status = 'active'
            """,
            (int(asset_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Asset {asset_id} not found")

        variant_row = None
        if bake_edits:
            if row["active_variant_id"] is not None:
                variant_row = rconn.execute(
                    """
                    SELECT rel_path, variant_type, status
                    FROM asset_variants
                    WHERE id = ? AND status = 'accepted'
                    """,
                    (int(row["active_variant_id"]),),
                ).fetchone()
            if variant_row is None:
                variant_row = rconn.execute(
                    """
                    SELECT rel_path, variant_type, status
                    FROM asset_variants
                    WHERE asset_id = ? AND is_active = 1 AND status = 'accepted'
                    ORDER BY created_at DESC, id DESC
                    LIMIT 1
                    """,
                    (int(asset_id),),
                ).fetchone()

        active_stack = get_active_edit_stack(rconn, int(asset_id)) if bake_edits else None

    root_path = Path(str(row["root_path"])).expanduser().resolve()
    orig_path = (root_path / str(row["rel_path"])).resolve()
    if not orig_path.is_relative_to(root_path) or not orig_path.is_file():
        raise FileNotFoundError(f"Original file not found on disk for asset {asset_id}")

    media_type = str(row["media_type"] or "photo")
    is_raw = bool(row["is_raw"])
    orig_stem = str(row["stem"] or orig_path.stem)

    # 1. Load pixels strictly O_RDONLY (preferring accepted active variant when bake_edits=True)
    used_rendered_export_variant = False
    rgb_u8: np.ndarray | None = None
    if bake_edits and variant_row is not None and variant_row["rel_path"]:
        variants_root = cfg.variants_dir.expanduser().resolve()
        candidate_var = (variants_root / str(variant_row["rel_path"])).resolve()
        if candidate_var.is_relative_to(variants_root) and candidate_var.is_file():
            rgb_u8 = _decode_rgb_readonly(candidate_var)
            used_rendered_export_variant = str(variant_row["variant_type"]) == "rendered_export"

    if rgb_u8 is None:
        rgb_u8 = _load_fullres_rgb_readonly(
            db,
            cfg,
            asset_id=int(asset_id),
            src_path=orig_path,
            media_type=media_type,
            is_raw=is_raw,
        )

    # 2. Apply active parametric edit stack when bake_edits=True (unless already rendered_export)
    if bake_edits and active_stack is not None and not used_rendered_export_variant:
        rgb_u8 = apply_parametric_recipe_fullres(
            rgb_u8,
            active_stack.recipe,
            asset_id=int(asset_id),
            config=cfg,
        )

    # 3. Resize to requested preset
    max_edge = SHARE_SIZE_PRESETS[size_preset]
    rgb_u8 = _resize_long_edge(rgb_u8, max_edge)

    # 4. Encode with strict metadata stripping or optional EXIF preservation
    if strip_metadata:
        out_bytes = _encode_stripped_rgb(rgb_u8, output_format, quality)
    else:
        exif_bytes = (
            _extract_safe_exif_bytes_readonly(orig_path)
            if media_type == "photo" and not is_raw
            else None
        )
        out_bytes = _encode_with_preserved_exif(rgb_u8, output_format, quality, exif_bytes)

    mime_type, ext = _FORMAT_META[output_format]
    suggested_filename = f"{sanitize_filename_stem(orig_stem)}.{ext}"
    return out_bytes, mime_type, suggested_filename


# ============================================================================
# Self-Contained Dark-Mode HTML Album Templates (Zero CDN / Zero Dependencies)
# ============================================================================

_ALBUM_CSS = """
:root {
  color-scheme: dark;
  --bg: #0f1117;
  --bg-card: #171a24;
  --bg-elev: #1f2433;
  --fg: #eef1f8;
  --fg-muted: #98a2b9;
  --border: #2a3042;
  --accent: #7aa2f7;
  --accent-hover: #89b4fa;
  --danger: #f7768e;
  --ok: #9ece6a;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--fg);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
  line-height: 1.5;
  min-height: 100vh;
}
a { color: var(--accent); text-decoration: none; }
header.album-header {
  max-width: 1440px;
  margin: 0 auto;
  padding: 2rem 1.5rem 1.25rem;
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-end;
  gap: 1rem;
}
header.album-header h1 {
  margin: 0;
  font-size: 1.8rem;
  font-weight: 600;
  letter-spacing: -0.02em;
}
.album-meta {
  margin-top: 0.35rem;
  color: var(--fg-muted);
  font-size: 0.9rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.65rem;
  align-items: center;
}
.pill {
  display: inline-flex;
  align-items: center;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  font-size: 0.78rem;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg-muted);
}
.pill.privacy {
  border-color: rgba(158, 206, 106, 0.35);
  color: var(--ok);
}
.gallery-grid {
  max-width: 1440px;
  margin: 0 auto;
  padding: 1.5rem;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 1rem;
}
.photo-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  transition: transform 0.15s ease, border-color 0.15s ease;
}
.photo-card:hover {
  transform: translateY(-2px);
  border-color: var(--accent);
}
.photo-thumb-btn {
  appearance: none;
  border: 0;
  padding: 0;
  margin: 0;
  background: #090b10;
  cursor: pointer;
  display: block;
  width: 100%;
  aspect-ratio: 4 / 3;
  overflow: hidden;
}
.photo-thumb-btn img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.photo-footer {
  padding: 0.6rem 0.75rem;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.82rem;
  color: var(--fg-muted);
}
.photo-caption {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  padding: 0.38rem 0.75rem;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg);
  font-size: 0.82rem;
  font-weight: 500;
  cursor: pointer;
}
.btn:hover {
  border-color: var(--accent);
  color: var(--accent-hover);
}
.btn-primary {
  background: var(--accent);
  color: #0b0e14;
  border-color: var(--accent);
}
.btn-primary:hover {
  background: var(--accent-hover);
  color: #0b0e14;
}
.lightbox {
  position: fixed;
  inset: 0;
  background: rgba(8, 10, 15, 0.94);
  display: none;
  flex-direction: column;
  z-index: 1000;
}
.lightbox.open { display: flex; }
.lb-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.85rem 1.25rem;
  border-bottom: 1px solid var(--border);
  gap: 0.75rem;
}
.lb-stage {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  position: relative;
  padding: 1rem 3.5rem;
  min-height: 0;
}
.lb-stage img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  border-radius: 6px;
}
.lb-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  width: 42px;
  height: 42px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: rgba(23, 26, 36, 0.85);
  color: var(--fg);
  font-size: 1.25rem;
  cursor: pointer;
}
.lb-nav.prev { left: 1rem; }
.lb-nav.next { right: 1rem; }
.lb-nav:hover { border-color: var(--accent); }
.lock-wrap {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1.5rem;
}
.lock-card {
  width: 100%;
  max-width: 400px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 2rem;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
}
.lock-card h1 {
  margin: 0 0 0.4rem;
  font-size: 1.4rem;
}
.lock-card p {
  margin: 0 0 1.25rem;
  color: var(--fg-muted);
  font-size: 0.92rem;
}
.lock-input {
  width: 100%;
  padding: 0.65rem 0.85rem;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--fg);
  font-size: 0.95rem;
  margin-bottom: 0.85rem;
}
.lock-err {
  color: var(--danger);
  font-size: 0.86rem;
  margin-bottom: 0.85rem;
}
"""


def render_password_prompt_html(
    *,
    title: str,
    unlock_action: str,
    error_message: str | None = None,
) -> str:
    """Render a zero-dependency dark-mode password prompt page for protected shared links."""
    safe_title = html.escape(title)
    safe_action = html.escape(unlock_action, quote=True)
    err_html = f'<div class="lock-err">{html.escape(error_message)}</div>' if error_message else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title} — Protected Album</title>
  <style>{_ALBUM_CSS}</style>
</head>
<body>
  <main class="lock-wrap">
    <form class="lock-card" method="post" action="{safe_action}">
      <h1>{safe_title}</h1>
      <p>This shared album is password-protected. Enter the password to view photos.</p>
      {err_html}
      <input
        class="lock-input"
        type="password"
        name="password"
        placeholder="Album password"
        autocomplete="current-password"
        required
        autofocus
      >
      <button class="btn btn-primary" type="submit" style="width:100%;padding:0.65rem 1rem;">
        Unlock Album
      </button>
    </form>
  </main>
</body>
</html>
"""


def render_album_html(
    *,
    title: str,
    items: list[dict[str, Any]],
    allow_download: bool = True,
    strip_metadata: bool = True,
    subtitle: str | None = None,
) -> str:
    """Render a self-contained zero-CDN dark-mode photo album HTML page with lightbox viewer.

    Each item in ``items`` expects: ``src``, ``download_src``, ``filename``, ``caption``, ``date``.
    """
    safe_title = html.escape(title)
    count_label = f"{len(items)} photo" if len(items) == 1 else f"{len(items)} photos"
    privacy_pill = '<span class="pill privacy">GPS &amp; Camera Info Stripped</span>' if strip_metadata else ""
    subtitle_html = f'<span class="pill">{html.escape(subtitle)}</span>' if subtitle else ""

    cards_html: list[str] = []
    js_items: list[dict[str, str]] = []
    for idx, item in enumerate(items):
        src = str(item["src"])
        dl_src = str(item.get("download_src") or src)
        fname = str(item.get("filename") or f"photo_{idx + 1}.jpg")
        caption = str(item.get("caption") or item.get("date") or fname)
        js_items.append(
            {
                "src": src,
                "download_src": dl_src,
                "filename": fname,
                "caption": caption,
            }
        )
        dl_btn = (
            f'<a class="btn" href="{html.escape(dl_src, quote=True)}" '
            f'download="{html.escape(fname, quote=True)}">Download</a>'
            if allow_download
            else ""
        )
        cards_html.append(
            f"""
    <article class="photo-card">
      <button class="photo-thumb-btn" type="button" data-idx="{idx}" aria-label="View {html.escape(fname, quote=True)}">
        <img src="{html.escape(src, quote=True)}" alt="{html.escape(caption, quote=True)}" loading="lazy">
      </button>
      <div class="photo-footer">
        <span class="photo-caption" title="{html.escape(caption, quote=True)}">{html.escape(caption)}</span>
        {dl_btn}
      </div>
    </article>"""
        )

    safe_json = gallery_exporter._safe_json_for_script(js_items)
    lb_download_html = (
        '<a id="lb-dl" class="btn btn-primary" href="#" download>Download</a>'
        if allow_download
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title} — Mirrormere Shared Album</title>
  <style>{_ALBUM_CSS}</style>
</head>
<body>
  <header class="album-header">
    <div>
      <h1>{safe_title}</h1>
      <div class="album-meta">
        <span>{count_label}</span>
        {privacy_pill}
        {subtitle_html}
      </div>
    </div>
  </header>
  <main class="gallery-grid">
    {"".join(cards_html)}
  </main>
  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Photo lightbox">
    <div class="lb-bar">
      <span id="lb-caption" style="color:var(--fg-muted);font-size:0.9rem;"></span>
      <div style="display:flex;gap:0.5rem;align-items:center;">
        {lb_download_html}
        <button id="lb-close" class="btn" type="button">Close (Esc)</button>
      </div>
    </div>
    <div class="lb-stage">
      <button id="lb-prev" class="lb-nav prev" type="button" aria-label="Previous photo">&#8249;</button>
      <img id="lb-img" src="" alt="">
      <button id="lb-next" class="lb-nav next" type="button" aria-label="Next photo">&#8250;</button>
    </div>
  </div>
  <script>
    const ITEMS = {safe_json};
    let currentIndex = 0;
    const lb = document.getElementById("lightbox");
    const lbImg = document.getElementById("lb-img");
    const lbCap = document.getElementById("lb-caption");
    const lbDl = document.getElementById("lb-dl");

    function showIndex(idx) {{
      if (!ITEMS.length) return;
      currentIndex = (idx + ITEMS.length) % ITEMS.length;
      const item = ITEMS[currentIndex];
      lbImg.src = item.src;
      lbImg.alt = item.caption || item.filename;
      lbCap.textContent = (currentIndex + 1) + " / " + ITEMS.length + " · " + (item.caption || item.filename);
      if (lbDl) {{
        lbDl.href = item.download_src;
        lbDl.setAttribute("download", item.filename);
      }}
      lb.classList.add("open");
    }}
    function closeLb() {{
      lb.classList.remove("open");
    }}
    document.querySelectorAll(".photo-thumb-btn").forEach((btn) => {{
      btn.addEventListener("click", () => showIndex(Number(btn.dataset.idx || 0)));
    }});
    document.getElementById("lb-close").addEventListener("click", closeLb);
    document.getElementById("lb-prev").addEventListener("click", () => showIndex(currentIndex - 1));
    document.getElementById("lb-next").addEventListener("click", () => showIndex(currentIndex + 1));
    document.addEventListener("keydown", (ev) => {{
      if (!lb.classList.contains("open")) return;
      if (ev.key === "Escape") closeLb();
      else if (ev.key === "ArrowLeft") showIndex(currentIndex - 1);
      else if (ev.key === "ArrowRight") showIndex(currentIndex + 1);
    }});
  </script>
</body>
</html>
"""


# ============================================================================
# Hosted Publishers: Encrypted Gallery, Self-Hosted Static, and S3 / R2 SigV4
# ============================================================================


def _fetch_asset_meta_map(db: Database, asset_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not asset_ids:
        return {}
    placeholders = ",".join("?" for _ in asset_ids)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            f"""
            SELECT a.id, a.filename, a.stem, a.captured_at_utc, a.user_caption,
                   v.scene_summary
            FROM assets a
            LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
            WHERE a.id IN ({placeholders}) AND a.status = 'active'
            """,
            tuple(asset_ids),
        ).fetchall()
    return {int(r["id"]): dict(r) for r in rows}


def publish_encrypted_gallery_for_assets(
    db: Database,
    config: BootstrapConfig,
    *,
    title: str,
    asset_ids: list[int],
    output_dir: str | None = None,
    password: str | None = None,
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: ShareSizePreset = "2k",
) -> dict[str, Any]:
    """Export selected assets as a zero-CDN static gallery (delegating encryption/HTML to gallery_exporter)."""
    meta_map = _fetch_asset_meta_map(db, asset_ids)
    missing = [aid for aid in asset_ids if aid not in meta_map]
    if missing:
        raise ValueError(f"Asset(s) not found: {missing}")

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = slugify_title(title)
    if output_dir and output_dir.strip():
        target_dir = Path(output_dir.strip()).expanduser().resolve()
    else:
        target_dir = (
            config.data_dir / "exports" / "encrypted_galleries" / f"{utc_stamp}_{slug}"
        ).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    clean_password = (password or "").strip()
    is_encrypted = bool(clean_password)
    manifest_items: list[dict[str, Any]] = []

    for idx, aid in enumerate(asset_ids, start=1):
        img_bytes, _mime, _fname = render_share_image(
            db,
            aid,
            strip_metadata=strip_metadata,
            bake_edits=bake_edits,
            size_preset=size_preset,
            output_format="webp",
            config=config,
        )
        vimg = pyvips.Image.new_from_buffer(img_bytes, "")
        w, h = int(vimg.width), int(vimg.height)
        if max(w, h) > gallery_exporter.THUMB_MAX_LONG_EDGE:
            thumb_img = pyvips.Image.thumbnail_buffer(
                img_bytes,
                gallery_exporter.THUMB_MAX_LONG_EDGE,
                size=pyvips.enums.Size.DOWN,
                linear=False,
            )
            thumb_bytes = bytes(thumb_img.write_to_buffer(".webp", Q=78, strip=True))
        else:
            thumb_bytes = img_bytes

        rec = meta_map[aid]
        caption = str(rec.get("user_caption") or rec.get("scene_summary") or "").strip()
        date_str = gallery_exporter._format_display_date(rec.get("captured_at_utc"))

        if is_encrypted:
            manifest_items.append(
                {
                    "index": idx,
                    "width": w,
                    "height": h,
                    "caption": caption,
                    "date": date_str,
                    "thumb_b64": base64.b64encode(thumb_bytes).decode("ascii"),
                    "image_b64": base64.b64encode(img_bytes).decode("ascii"),
                }
            )
        else:
            img_rel = f"images/{idx:04d}.webp"
            thumb_rel = f"thumbs/{idx:04d}.webp"
            gallery_exporter._write_bytes_atomic(target_dir / img_rel, img_bytes)
            gallery_exporter._write_bytes_atomic(target_dir / thumb_rel, thumb_bytes)
            manifest_items.append(
                {
                    "index": idx,
                    "width": w,
                    "height": h,
                    "caption": caption,
                    "date": date_str,
                    "thumb_src": thumb_rel,
                    "image_src": img_rel,
                }
            )

    manifest = {
        "title": title.strip(),
        "subtitle": "",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": manifest_items,
    }
    if is_encrypted:
        envelope = gallery_exporter.encrypt_gallery_payload(manifest, clean_password)
        html_content = gallery_exporter._render_encrypted_html(envelope)
    else:
        html_content = gallery_exporter._render_unencrypted_html(manifest)

    gallery_exporter._write_bytes_atomic(target_dir / "index.html", html_content.encode("utf-8"))

    mode_label = "AES-256-GCM encrypted gallery" if is_encrypted else "static gallery"
    return {
        "provider": "encrypted_gallery",
        "published_count": len(manifest_items),
        "output_dir": str(target_dir),
        "url": None,
        "message": f"Exported {len(manifest_items)} photo(s) as {mode_label} to {target_dir}.",
    }


def build_static_album_bundle(
    db: Database,
    config: BootstrapConfig,
    *,
    title: str,
    asset_ids: list[int],
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: ShareSizePreset = "2k",
    output_format: ShareOutputFormat = "jpeg",
) -> tuple[str, list[tuple[str, bytes, str]]]:
    """Build in-memory (index_html, [(rel_path, file_bytes, mime_type), ...]) for a static album."""
    meta_map = _fetch_asset_meta_map(db, asset_ids)
    missing = [aid for aid in asset_ids if aid not in meta_map]
    if missing:
        raise ValueError(f"Asset(s) not found: {missing}")

    files: list[tuple[str, bytes, str]] = []
    html_items: list[dict[str, Any]] = []
    used_names: set[str] = set()

    for idx, aid in enumerate(asset_ids, start=1):
        img_bytes, mime_type, suggested_name = render_share_image(
            db,
            aid,
            strip_metadata=strip_metadata,
            bake_edits=bake_edits,
            size_preset=size_preset,
            output_format=output_format,
            config=config,
        )
        base_name = f"{idx:04d}_{suggested_name}"
        if base_name in used_names:
            stem_part, ext_part = base_name.rsplit(".", 1)
            base_name = f"{stem_part}_{aid}.{ext_part}"
        used_names.add(base_name)

        rel_path = f"photos/{base_name}"
        files.append((rel_path, img_bytes, mime_type))

        rec = meta_map[aid]
        date_str = gallery_exporter._format_display_date(rec.get("captured_at_utc"))
        caption = str(rec.get("user_caption") or rec.get("scene_summary") or date_str or suggested_name).strip()
        html_items.append(
            {
                "src": rel_path,
                "download_src": rel_path,
                "filename": suggested_name,
                "caption": caption,
                "date": date_str,
            }
        )

    index_html = render_album_html(
        title=title.strip(),
        items=html_items,
        allow_download=True,
        strip_metadata=strip_metadata,
    )
    return index_html, files


def publish_self_hosted_static_album(
    db: Database,
    config: BootstrapConfig,
    *,
    title: str,
    asset_ids: list[int],
    output_dir: str | None = None,
    public_base_url: str | None = None,
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: ShareSizePreset = "2k",
) -> dict[str, Any]:
    """Generate a self-contained static dark-mode HTML album folder (index.html + photos/*.jpg)."""
    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = slugify_title(title)
    if output_dir and output_dir.strip():
        target_dir = Path(output_dir.strip()).expanduser().resolve()
    else:
        target_dir = (
            config.data_dir / "exports" / "static_albums" / f"{utc_stamp}_{slug}"
        ).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    index_html, files = build_static_album_bundle(
        db,
        config,
        title=title,
        asset_ids=asset_ids,
        strip_metadata=strip_metadata,
        bake_edits=bake_edits,
        size_preset=size_preset,
        output_format="jpeg",
    )

    for rel_path, data, _mime in files:
        _write_bytes_atomic(target_dir / rel_path, data)
    _write_bytes_atomic(target_dir / "index.html", index_html.encode("utf-8"))

    public_url: str | None = None
    if public_base_url and public_base_url.strip():
        public_url = f"{public_base_url.strip().rstrip('/')}/{slug}/"

    return {
        "provider": "self_hosted_static",
        "published_count": len(files),
        "output_dir": str(target_dir),
        "url": public_url,
        "message": f"Built static HTML album ({len(files)} photo(s)) at {target_dir}.",
    }


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sign_aws_sigv4_headers(
    *,
    method: str,
    url: str,
    payload: bytes,
    access_key_id: str,
    secret_access_key: str,
    region: str = "auto",
    service: str = "s3",
    content_type: str = "application/octet-stream",
    now: datetime | None = None,
) -> dict[str, str]:
    """Compute AWS Signature Version 4 headers for S3 / Cloudflare R2 / Backblaze B2."""
    dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")

    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")
    canonical_querystring = parsed.query or ""
    payload_hash = hashlib.sha256(payload).hexdigest()

    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "content-type;host;x-amz-content-sha256;x-amz-date"

    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_querystring,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    algorithm = "AWS4-HMAC-SHA256"
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            algorithm,
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(("AWS4" + secret_access_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(
        k_signing,
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    authorization = (
        f"{algorithm} Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return {
        "Content-Type": content_type,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
        "Authorization": authorization,
    }


def publish_to_s3_r2(
    db: Database,
    config: BootstrapConfig,
    *,
    title: str,
    asset_ids: list[int],
    endpoint_url: str,
    bucket: str,
    public_base_url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str = "auto",
    key_prefix: str = "albums",
    strip_metadata: bool = True,
    bake_edits: bool = True,
    size_preset: ShareSizePreset = "2k",
    http_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Upload a clean static dark-mode album bundle to S3 / Cloudflare R2 / B2 via AWS SigV4."""
    clean_endpoint = endpoint_url.strip().rstrip("/")
    clean_bucket = bucket.strip().strip("/")
    clean_public = public_base_url.strip().rstrip("/")
    if not clean_endpoint or not clean_endpoint.startswith(("http://", "https://")):
        raise ValueError("S3/R2 endpoint_url must be a valid http(s) URL")
    if not clean_bucket:
        raise ValueError("S3/R2 bucket is required")
    if not clean_public:
        raise ValueError("S3/R2 public_base_url is required")
    if not access_key_id.strip() or not secret_access_key.strip():
        raise ValueError("S3/R2 access_key_id and secret_access_key are required")

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    slug = slugify_title(title)
    clean_prefix = key_prefix.strip().strip("/")
    album_prefix = f"{clean_prefix}/{utc_stamp}-{slug}" if clean_prefix else f"{utc_stamp}-{slug}"

    index_html, files = build_static_album_bundle(
        db,
        config,
        title=title,
        asset_ids=asset_ids,
        strip_metadata=strip_metadata,
        bake_edits=bake_edits,
        size_preset=size_preset,
        output_format="jpeg",
    )

    objects_to_upload: list[tuple[str, bytes, str]] = [
        (f"{album_prefix}/{rel_path}", data, mime) for rel_path, data, mime in files
    ]
    objects_to_upload.append(
        (f"{album_prefix}/index.html", index_html.encode("utf-8"), "text/html; charset=utf-8")
    )

    with httpx.Client(transport=http_transport, timeout=30.0) as client:
        for obj_key, payload, content_type in objects_to_upload:
            put_url = f"{clean_endpoint}/{clean_bucket}/{obj_key}"
            headers = sign_aws_sigv4_headers(
                method="PUT",
                url=put_url,
                payload=payload,
                access_key_id=access_key_id.strip(),
                secret_access_key=secret_access_key.strip(),
                region=region.strip() or "auto",
                service="s3",
                content_type=content_type,
            )
            resp = client.put(put_url, content=payload, headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"S3/R2 upload failed for {obj_key} with HTTP {resp.status_code}: {resp.text[:200]}"
                )

    album_url = f"{clean_public}/{album_prefix}/index.html"
    return {
        "provider": "s3_r2",
        "published_count": len(files),
        "output_dir": None,
        "url": album_url,
        "message": f"Uploaded {len(files)} photo(s) + album page to {clean_bucket}/{album_prefix}.",
    }
