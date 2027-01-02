"""Zero-CDN Static Web Gallery Exporter with optional PBKDF2 + AES-256-GCM WebCrypto encryption (Sprint 2C T3.4)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.collections import get_collection, get_collection_assets
from mirrormere.db.queries.edits_cloud import get_active_edit_stack
from mirrormere.models import (
    ParametricRecipe,
    StaticGalleryExportRequest,
    StaticGalleryExportResult,
)
from mirrormere.worker.handlers.edit_renderer import apply_parametric_recipe_fullres
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

PBKDF2_ITERATIONS = 200_000
PBKDF2_SALT_BYTES = 16
AES_GCM_IV_BYTES = 12
THUMB_MAX_LONG_EDGE = 480


def _read_file_readonly(path: Path) -> bytes:
    """Open and read a source file strictly O_RDONLY (never mutates original libraries)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        chunks: list[bytes] = []
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                buf = fh.read(256 * 1024)
                if not buf:
                    break
                chunks.append(buf)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".tmp.{target.name}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _normalize_vips_srgb(img: pyvips.Image) -> pyvips.Image:
    out = img
    try:
        if out.get_typeof("icc-profile-data") != 0:
            out = out.icc_transform("srgb", embedded=True)
        elif out.interpretation not in ("srgb", "b-w"):
            out = out.colourspace("srgb")
    except Exception:
        with contextlib.suppress(Exception):
            if out.interpretation != "srgb":
                out = out.colourspace("srgb")
    if out.bands == 4:
        out = out.flatten(background=[0, 0, 0])
    if out.format != "uchar":
        with contextlib.suppress(Exception):
            out = out.cast("uchar")
    return out


def _vips_to_rgb_u8(img: pyvips.Image) -> np.ndarray:
    norm = _normalize_vips_srgb(img)
    if norm.bands == 1:
        norm = norm.colourspace("srgb")
    elif norm.bands == 2:
        norm = norm.extract_band(0).colourspace("srgb")
    elif norm.bands > 3:
        norm = norm.extract_band(0, n=3)
    if norm.format != "uchar":
        norm = norm.cast("uchar")
    raw = norm.write_to_memory()
    arr = np.frombuffer(raw, dtype=np.uint8).reshape((int(norm.height), int(norm.width), int(norm.bands)))
    if arr.shape[2] == 1:
        arr = np.repeat(arr, 3, axis=2)
    return np.ascontiguousarray(arr[:, :, :3])


def _render_stripped_gallery_webp(
    db: Database,
    config: BootstrapConfig,
    *,
    asset_id: int,
    src_path: Path,
    media_type: str,
    is_raw: bool,
    variant_path: Path | None,
    max_long_edge: int,
    recipe: ParametricRecipe | None = None,
) -> tuple[bytes, bytes, int, int]:
    """Render EXIF-stripped display WebP (<= max_long_edge) & thumbnail WebP strictly O_RDONLY.

    When `recipe` is supplied, applies the unified 32-bit linear darkroom via
    `apply_parametric_recipe_fullres` before resizing and EXIF-stripping.
    """
    clamped_edge = max(320, min(int(max_long_edge), 4096))

    # Prefer active accepted AI variant if present on disk; else read original O_RDONLY (or proxy for RAW/video)
    if variant_path is not None and variant_path.is_file():
        raw_bytes = _read_file_readonly(variant_path)
        if recipe is not None:
            src_img = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
            rgb_u8 = _vips_to_rgb_u8(src_img)
            edited_u8 = apply_parametric_recipe_fullres(
                rgb_u8, recipe, asset_id=asset_id, config=config, db=db
            )
            eh, ew = int(edited_u8.shape[0]), int(edited_u8.shape[1])
            display_img = pyvips.Image.new_from_memory(edited_u8.data, ew, eh, 3, "uchar")
            if max(ew, eh) > clamped_edge:
                display_img = display_img.thumbnail_image(
                    clamped_edge, size=pyvips.enums.Size.DOWN, linear=False
                )
        else:
            display_img = pyvips.Image.thumbnail_buffer(
                raw_bytes,
                clamped_edge,
                size=pyvips.enums.Size.DOWN,
                linear=False,
            )
    elif media_type == "photo" and not is_raw and src_path.is_file():
        raw_bytes = _read_file_readonly(src_path)
        if recipe is not None:
            src_img = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
            rgb_u8 = _vips_to_rgb_u8(src_img)
            edited_u8 = apply_parametric_recipe_fullres(
                rgb_u8, recipe, asset_id=asset_id, config=config, db=db
            )
            eh, ew = int(edited_u8.shape[0]), int(edited_u8.shape[1])
            display_img = pyvips.Image.new_from_memory(edited_u8.data, ew, eh, 3, "uchar")
            if max(ew, eh) > clamped_edge:
                display_img = display_img.thumbnail_image(
                    clamped_edge, size=pyvips.enums.Size.DOWN, linear=False
                )
        else:
            display_img = pyvips.Image.thumbnail_buffer(
                raw_bytes,
                clamped_edge,
                size=pyvips.enums.Size.DOWN,
                linear=False,
            )
    else:
        proxy_path = ensure_proxy(db, config, asset_id, "loupe_2560")
        raw_bytes = _read_file_readonly(proxy_path)
        if recipe is not None:
            src_img = pyvips.Image.new_from_buffer(raw_bytes, "").autorot()
            rgb_u8 = _vips_to_rgb_u8(src_img)
            edited_u8 = apply_parametric_recipe_fullres(
                rgb_u8, recipe, asset_id=asset_id, config=config, db=db
            )
            eh, ew = int(edited_u8.shape[0]), int(edited_u8.shape[1])
            display_img = pyvips.Image.new_from_memory(edited_u8.data, ew, eh, 3, "uchar")
            if max(ew, eh) > clamped_edge:
                display_img = display_img.thumbnail_image(
                    clamped_edge, size=pyvips.enums.Size.DOWN, linear=False
                )
        else:
            display_img = pyvips.Image.thumbnail_buffer(
                raw_bytes,
                clamped_edge,
                size=pyvips.enums.Size.DOWN,
                linear=False,
            )

    display_img = _normalize_vips_srgb(display_img)
    width = int(display_img.width)
    height = int(display_img.height)

    # strip=True guarantees 0 EXIF, 0 GPS, 0 IPTC, 0 XMP, and 0 ICC metadata bytes
    display_webp: bytes = display_img.write_to_buffer(".webp", Q=84, strip=True)

    thumb_edge = min(THUMB_MAX_LONG_EDGE, clamped_edge)
    if max(width, height) > thumb_edge:
        thumb_img = pyvips.Image.thumbnail_buffer(
            display_webp,
            thumb_edge,
            size=pyvips.enums.Size.DOWN,
            linear=False,
        )
        thumb_img = _normalize_vips_srgb(thumb_img)
        thumb_webp: bytes = thumb_img.write_to_buffer(".webp", Q=78, strip=True)
    else:
        thumb_webp = display_webp

    return display_webp, thumb_webp, width, height


def derive_gallery_key(
    password: str,
    salt: bytes,
    iterations: int = PBKDF2_ITERATIONS,
) -> bytes:
    """Derive a 32-byte AES-256 key from password + salt using PBKDF2-HMAC-SHA256."""
    if not password:
        raise ValueError("Password must not be empty for encrypted gallery export")
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        int(iterations),
        dklen=32,
    )


def encrypt_gallery_binary(data: bytes, key: bytes) -> bytes:
    """Encrypt binary payload (e.g. WebP bytes) as `iv (12 bytes) || AES-256-GCM ciphertext+tag`."""
    iv = os.urandom(AES_GCM_IV_BYTES)
    ciphertext = AESGCM(key).encrypt(iv, data, None)
    return iv + ciphertext


def decrypt_gallery_binary(enc_bytes: bytes, key: bytes) -> bytes:
    """Decrypt a binary `.webp.enc` file created by `encrypt_gallery_binary`."""
    if len(enc_bytes) <= AES_GCM_IV_BYTES + 16:
        raise ValueError("Encrypted gallery binary payload is too short")
    iv = enc_bytes[:AES_GCM_IV_BYTES]
    ciphertext = enc_bytes[AES_GCM_IV_BYTES:]
    return AESGCM(key).decrypt(iv, ciphertext, None)


def encrypt_gallery_payload(
    payload: dict[str, Any],
    password: str,
    *,
    salt: bytes | None = None,
    key: bytes | None = None,
    version: int = 2,
) -> dict[str, Any]:
    """Encrypt gallery JSON payload with PBKDF2-HMAC-SHA256 (200,000 iters) + AES-256-GCM."""
    if not password and key is None:
        raise ValueError("Password must not be empty for encrypted gallery export")
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    eff_salt = salt if salt is not None else os.urandom(PBKDF2_SALT_BYTES)
    iv = os.urandom(AES_GCM_IV_BYTES)
    eff_key = key if key is not None else derive_gallery_key(password, eff_salt, PBKDF2_ITERATIONS)
    ciphertext = AESGCM(eff_key).encrypt(iv, plaintext, None)
    return {
        "v": int(version),
        "kdf": "PBKDF2-SHA256",
        "iterations": PBKDF2_ITERATIONS,
        "cipher": "AES-256-GCM",
        "salt_b64": base64.b64encode(eff_salt).decode("ascii"),
        "iv_b64": base64.b64encode(iv).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_gallery_envelope(envelope: dict[str, Any], password: str) -> dict[str, Any]:
    """Decrypt an AES-256-GCM gallery envelope created by encrypt_gallery_payload."""
    salt = base64.b64decode(str(envelope["salt_b64"]))
    iv = base64.b64decode(str(envelope["iv_b64"]))
    ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]))
    iterations = int(envelope.get("iterations", PBKDF2_ITERATIONS))
    key = derive_gallery_key(password, salt, iterations)
    plaintext = AESGCM(key).decrypt(iv, ciphertext, None)
    parsed = json.loads(plaintext.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Decrypted gallery payload is not a JSON object")
    return parsed


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for inline HTML <script> embedding."""
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _format_display_date(captured_at_utc: str | None) -> str:
    if not captured_at_utc:
        return ""
    raw = str(captured_at_utc).strip()
    if len(raw) >= 10:
        return raw[:10]
    return raw


def _load_offline_gallery_assets() -> tuple[str, str]:
    """Load the Vite-built offline gallery CSS & JS bundles from static/share."""
    from mirrormere.worker.handlers.share_gallery_html import read_share_static_asset

    return (
        read_share_static_asset("offline-gallery.css"),
        read_share_static_asset("offline-gallery.js"),
    )


def _render_unencrypted_html(manifest: dict[str, Any]) -> str:
    safe_title = html.escape(str(manifest.get("title") or "Photo Gallery"))
    manifest_json = _safe_json_for_script(manifest)
    offline_css, offline_js = _load_offline_gallery_assets()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title}</title>
  <style>{offline_css}</style>
</head>
<body>
  <main id="gallery-root">
    <header class="header">
      <h1 id="gallery-title">{safe_title}</h1>
      <p id="gallery-subtitle" class="hidden"></p>
      <div id="gallery-meta" class="meta-line"></div>
    </header>
    <section id="gallery-grid" class="grid" aria-label="Gallery photos"></section>
  </main>
  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Photo lightbox">
    <img id="lb-img" src="" alt="">
    <div class="lb-bar">
      <div id="lb-caption" class="lb-text"></div>
      <div id="lb-counter"></div>
      <div class="lb-controls">
        <button id="lb-prev" class="btn" type="button">Prev</button>
        <button id="lb-next" class="btn" type="button">Next</button>
        <button id="lb-close" class="btn" type="button">Close</button>
      </div>
    </div>
  </div>
  <script type="application/json" id="mm-offline-manifest">{manifest_json}</script>
  <script>{offline_js}</script>
</body>
</html>
"""


def _render_inline_encrypted_html(envelope: dict[str, Any]) -> str:
    """Backward-compatible single-file encrypted HTML renderer (used by share_renderer.py)."""
    envelope_json = _safe_json_for_script(envelope)
    offline_css, offline_js = _load_offline_gallery_assets()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Protected Photo Gallery</title>
  <style>{offline_css}</style>
</head>
<body>
  <section id="lock-screen" class="lock-screen">
    <form id="unlock-form" class="lock-card" autocomplete="off">
      <h1>Protected Gallery</h1>
      <p>Enter the gallery password to decrypt and view photos locally in your browser (AES-256-GCM).</p>
      <input id="pw-input" type="password" placeholder="Gallery password" required autofocus>
      <button id="unlock-btn" class="btn btn-primary" type="submit">Unlock Gallery</button>
      <div id="lock-err" class="lock-err" role="alert"></div>
    </form>
  </section>
  <main id="gallery-root" class="hidden">
    <header class="header">
      <h1 id="gallery-title"></h1>
      <p id="gallery-subtitle" class="hidden"></p>
      <div id="gallery-meta" class="meta-line"></div>
    </header>
    <section id="gallery-grid" class="grid" aria-label="Gallery photos"></section>
  </main>
  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Photo lightbox">
    <img id="lb-img" src="" alt="">
    <div class="lb-bar">
      <div id="lb-caption" class="lb-text"></div>
      <div id="lb-counter"></div>
      <div class="lb-controls">
        <button id="lb-prev" class="btn" type="button">Prev</button>
        <button id="lb-next" class="btn" type="button">Next</button>
        <button id="lb-close" class="btn" type="button">Close</button>
      </div>
    </div>
  </div>
  <script>const ENCRYPTED_GALLERY = {envelope_json};window.__MM_OFFLINE_ENVELOPE = ENCRYPTED_GALLERY;</script>
  <script>{offline_js}</script>
</body>
</html>
"""


def _render_encrypted_html(manifest_or_envelope: str | dict[str, Any] = "manifest.enc") -> str:
    if isinstance(manifest_or_envelope, dict):
        return _render_inline_encrypted_html(manifest_or_envelope)
    manifest_rel_path = str(manifest_or_envelope)
    config_json = _safe_json_for_script(
        {
            "v": 2,
            "manifest_src": manifest_rel_path,
            "kdf": "PBKDF2-SHA256",
            "iterations": PBKDF2_ITERATIONS,
            "cipher": "AES-256-GCM",
        }
    )
    offline_css, offline_js = _load_offline_gallery_assets()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Protected Photo Gallery</title>
  <style>{offline_css}</style>
</head>
<body>
  <section id="lock-screen" class="lock-screen">
    <form id="unlock-form" class="lock-card" autocomplete="off">
      <h1>Protected Gallery</h1>
      <p>Enter the gallery password to decrypt photos lazily in your browser (AES-256-GCM).</p>
      <input id="pw-input" type="password" placeholder="Gallery password" required autofocus>
      <button id="unlock-btn" class="btn btn-primary" type="submit">Unlock Gallery</button>
      <div id="lock-err" class="lock-err" role="alert"></div>
    </form>
  </section>
  <main id="gallery-root" class="hidden">
    <header class="header">
      <h1 id="gallery-title"></h1>
      <p id="gallery-subtitle" class="hidden"></p>
      <div id="gallery-meta" class="meta-line"></div>
    </header>
    <section id="gallery-grid" class="grid" aria-label="Gallery photos"></section>
  </main>
  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Photo lightbox">
    <img id="lb-img" src="" alt="">
    <div class="lb-bar">
      <div id="lb-caption" class="lb-text"></div>
      <div id="lb-counter"></div>
      <div class="lb-controls">
        <button id="lb-prev" class="btn" type="button">Prev</button>
        <button id="lb-next" class="btn" type="button">Next</button>
        <button id="lb-close" class="btn" type="button">Close</button>
      </div>
    </div>
  </div>
  <script type="application/json" id="mm-offline-config">{config_json}</script>
  <script>{offline_js}</script>
</body>
</html>
"""


def export_static_web_gallery(
    db: Database,
    config: BootstrapConfig,
    collection_id: int,
    req: StaticGalleryExportRequest,
) -> StaticGalleryExportResult:
    """Export a collection as a zero-CDN dark-mode static HTML gallery (optionally AES-256-GCM encrypted)."""
    with db.read_conn() as rconn:
        collection = get_collection(rconn, collection_id)
        if collection is None:
            raise ValueError(f"Collection {collection_id} not found")

        asset_summaries = []
        cursor: str | None = None
        while True:
            page = get_collection_assets(rconn, collection_id, limit=500, cursor=cursor)
            if page is None or not page.items:
                break
            asset_summaries.extend(page.items)
            if not page.next_cursor:
                break
            cursor = page.next_cursor

        asset_records: list[dict[str, Any]] = []
        recipes_by_asset: dict[int, ParametricRecipe | None] = {}
        for summary in asset_summaries:
            row = rconn.execute(
                """
                SELECT
                    a.id,
                    a.rel_path,
                    a.media_type,
                    a.is_raw,
                    a.captured_at_utc,
                    a.user_caption,
                    a.active_variant_id,
                    l.root_path,
                    v.scene_summary,
                    av.rel_path AS variant_rel_path,
                    av.variant_type AS variant_type,
                    av.status AS variant_status
                FROM assets a
                JOIN libraries l ON l.id = a.library_id
                LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
                LEFT JOIN asset_variants av ON av.id = a.active_variant_id AND av.status != 'deleted'
                WHERE a.id = ?
                """,
                (summary.id,),
            ).fetchone()
            if row is None:
                continue
            rec_dict = dict(row)
            asset_records.append(rec_dict)
            active_stack = get_active_edit_stack(rconn, int(summary.id))
            # Avoid double-applying recipe if active variant is already a rendered_export
            is_rendered_export = str(rec_dict.get("variant_type") or "") == "rendered_export"
            recipes_by_asset[int(summary.id)] = (
                active_stack.recipe if (active_stack is not None and not is_rendered_export) else None
            )

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    if req.output_dir:
        output_dir = Path(req.output_dir).expanduser().resolve()
    else:
        output_dir = config.data_dir / "exports" / "galleries" / f"collection_{collection_id}_{utc_stamp}"
    output_dir.mkdir(parents=True, exist_ok=True)

    password = (req.password or "").strip()
    is_encrypted = bool(password)

    # Derive gallery master AES-256 key once for per-photo binary .webp.enc + manifest.enc
    enc_salt: bytes | None = None
    enc_key: bytes | None = None
    if is_encrypted:
        enc_salt = os.urandom(PBKDF2_SALT_BYTES)
        enc_key = derive_gallery_key(password, enc_salt, PBKDF2_ITERATIONS)

    gallery_title = (req.title or collection.name or f"Collection {collection_id}").strip()
    gallery_subtitle = (
        req.subtitle.strip()
        if req.subtitle is not None
        else (collection.description or "").strip()
    )

    manifest_items: list[dict[str, Any]] = []
    written_files: list[Path] = []

    for idx, rec in enumerate(asset_records, start=1):
        aid = int(rec["id"])
        src_path = Path(str(rec["root_path"])).expanduser().resolve() / str(rec["rel_path"])
        variant_path: Path | None = None
        if rec.get("variant_rel_path"):
            cand_var = config.variants_dir / str(rec["variant_rel_path"])
            if cand_var.is_file():
                variant_path = cand_var

        display_webp, thumb_webp, w, h = _render_stripped_gallery_webp(
            db,
            config,
            asset_id=aid,
            src_path=src_path,
            media_type=str(rec["media_type"]),
            is_raw=bool(rec["is_raw"]),
            variant_path=variant_path,
            max_long_edge=req.max_long_edge,
            recipe=recipes_by_asset.get(aid),
        )

        caption = ""
        if req.include_captions:
            caption = str(rec.get("user_caption") or rec.get("scene_summary") or "").strip()
        date_str = _format_display_date(rec.get("captured_at_utc")) if req.include_dates else ""

        if is_encrypted:
            assert enc_key is not None
            img_enc_rel = f"images/{idx:04d}.webp.enc"
            thumb_enc_rel = f"thumbs/{idx:04d}.webp.enc"
            img_enc_path = output_dir / img_enc_rel
            thumb_enc_path = output_dir / thumb_enc_rel
            _write_bytes_atomic(img_enc_path, encrypt_gallery_binary(display_webp, enc_key))
            _write_bytes_atomic(thumb_enc_path, encrypt_gallery_binary(thumb_webp, enc_key))
            written_files.extend([img_enc_path, thumb_enc_path])
            manifest_items.append(
                {
                    "index": idx,
                    "width": w,
                    "height": h,
                    "caption": caption,
                    "date": date_str,
                    "thumb_enc": thumb_enc_rel,
                    "image_enc": img_enc_rel,
                }
            )
        else:
            img_rel = f"images/{idx:04d}.webp"
            thumb_rel = f"thumbs/{idx:04d}.webp"
            img_path = output_dir / img_rel
            thumb_path = output_dir / thumb_rel
            _write_bytes_atomic(img_path, display_webp)
            _write_bytes_atomic(thumb_path, thumb_webp)
            written_files.extend([img_path, thumb_path])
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

    manifest: dict[str, Any] = {
        "title": gallery_title,
        "subtitle": gallery_subtitle,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": manifest_items,
    }

    if is_encrypted:
        envelope = encrypt_gallery_payload(manifest, password, salt=enc_salt, key=enc_key, version=2)
        manifest_enc_path = output_dir / "manifest.enc"
        _write_bytes_atomic(
            manifest_enc_path,
            json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )
        written_files.append(manifest_enc_path)
        html_content = _render_encrypted_html("manifest.enc")
    else:
        html_content = _render_unencrypted_html(manifest)

    index_path = output_dir / "index.html"
    _write_bytes_atomic(index_path, html_content.encode("utf-8"))
    written_files.append(index_path)

    total_bytes = sum(p.stat().st_size for p in written_files if p.is_file())
    return StaticGalleryExportResult(
        collection_id=collection_id,
        output_dir=str(output_dir),
        index_html_path=str(index_path),
        asset_count=len(manifest_items),
        encrypted=is_encrypted,
        total_bytes=total_bytes,
    )
