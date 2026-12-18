"""Print-ready Photo Book PDF (ReportLab) & 300-DPI spread JPEG exporter + palette extractor."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import threading
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyvips
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.books import get_photo_book_detail, get_template_slot_boxes_mm
from mirrormere.db.queries.edits_cloud import get_active_edit_stack
from mirrormere.models import (
    BookExportRequest,
    BookExportResult,
    ParametricRecipe,
    PhotoBookDetailOut,
    PhotoBookSlotOut,
    PhotoBookSpreadOut,
)
from mirrormere.worker.handlers.proxies import ensure_proxy

logger = logging.getLogger(__name__)

_PAPER_BG_HEX = "#FAF9F6"
_INK_DARK_HEX = "#1F2328"
_INK_MUTED_HEX = "#57606A"
_PRINT_DPI = 300.0
_MM_PER_INCH = 25.4


def extract_spread_palette(
    db: Database,
    config: BootstrapConfig,
    asset_ids: list[int],
    *,
    max_colors: int = 6,
) -> list[str]:
    """Extract a harmonious hex palette from VLM dominant_colors_json or Pillow quantization on micro_320."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids if aid is not None))
    if not unique_ids:
        return []

    palette: list[str] = []
    missing_vlm_ids: list[int] = []

    with db.read_conn() as rconn:
        for aid in unique_ids:
            row = rconn.execute(
                """
                SELECT dominant_colors_json FROM vlm_annotations
                WHERE asset_id = ? AND is_active = 1
                LIMIT 1
                """,
                (aid,),
            ).fetchone()
            added_from_vlm = False
            if row is not None and row["dominant_colors_json"]:
                try:
                    cols = json.loads(str(row["dominant_colors_json"]))
                    if isinstance(cols, list):
                        for c in cols:
                            cs = str(c).strip()
                            if cs.startswith("#") and len(cs) in (4, 7) and cs.lower() not in {p.lower() for p in palette}:
                                palette.append(cs)
                                added_from_vlm = True
                                if len(palette) >= max_colors:
                                    return palette
                except json.JSONDecodeError:
                    pass
            if not added_from_vlm:
                missing_vlm_ids.append(aid)

    # Quantize micro_320 proxies for assets without VLM color metadata
    for aid in missing_vlm_ids:
        if len(palette) >= max_colors:
            break
        try:
            proxy_path = ensure_proxy(db, config, aid, "micro_320")
            with Image.open(proxy_path) as im:
                small = im.convert("RGB")
                small.thumbnail((96, 96))
                quant = small.quantize(colors=3, method=Image.Quantize.MEDIANCUT)
                raw_pal = quant.getpalette() or []
                counts = quant.getcolors() or []
                counts.sort(key=lambda item: item[0], reverse=True)
                for _, color_idx in counts[:3]:
                    base = int(color_idx) * 3
                    if base + 2 < len(raw_pal):
                        r, g, b = raw_pal[base], raw_pal[base + 1], raw_pal[base + 2]
                        hx = f"#{r:02x}{g:02x}{b:02x}"
                        if hx not in {p.lower() for p in palette}:
                            palette.append(hx)
                            if len(palette) >= max_colors:
                                break
        except Exception as exc:
            logger.debug("Palette quantization fallback skipped for asset %d: %s", aid, exc)

    return palette[:max_colors]


def _load_image_readonly(path: Path) -> Image.Image:
    """Open an original or variant image strictly O_RDONLY and convert to sRGB Pillow Image."""
    fd = os.open(path, os.O_RDONLY)
    try:
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read()
    finally:
        os.close(fd)

    try:
        with Image.open(io.BytesIO(data)) as im:
            oriented = ImageOps.exif_transpose(im)
            return oriented.convert("RGB")
    except Exception:
        # Fallback to pyvips for HEIC/RAW formats not natively decoded by Pillow
        vimg = pyvips.Image.new_from_file(str(path), access="sequential")
        vimg = vimg.autorot()
        if vimg.interpretation != "srgb":
            with contextlib.suppress(Exception):
                vimg = vimg.colourspace("srgb")
        png_bytes: bytes = vimg.write_to_buffer(".png")
        with Image.open(io.BytesIO(png_bytes)) as im:
            return im.convert("RGB")


def _apply_parametric_recipe(img: Image.Image, recipe: ParametricRecipe | None) -> Image.Image:
    """Apply non-destructive Track 1 ParametricRecipe edits in memory for print rendering."""
    if recipe is None:
        return img

    out = img
    if recipe.rotation_90:
        # Pillow rotates counter-clockwise; clockwise 90 deg = -90
        out = out.rotate(-int(recipe.rotation_90), expand=True)
    if recipe.flip_h:
        out = ImageOps.mirror(out)
    if recipe.flip_v:
        out = ImageOps.flip(out)
    if abs(recipe.straighten_deg) > 1e-3:
        out = out.rotate(-float(recipe.straighten_deg), resample=Image.Resampling.BICUBIC, expand=False)

    # Apply normalized recipe crop
    if (
        recipe.crop_x > 1e-5
        or recipe.crop_y > 1e-5
        or recipe.crop_w < (1.0 - 1e-5)
        or recipe.crop_h < (1.0 - 1e-5)
    ):
        w, h = out.size
        x1 = max(0, int(round(recipe.crop_x * w)))
        y1 = max(0, int(round(recipe.crop_y * h)))
        x2 = min(w, int(round((recipe.crop_x + recipe.crop_w) * w)))
        y2 = min(h, int(round((recipe.crop_y + recipe.crop_h) * h)))
        if x2 > x1 + 4 and y2 > y1 + 4:
            out = out.crop((x1, y1, x2, y2))

    # Apply restrained tonal/color adjustments
    if abs(recipe.exposure_ev) > 1e-3:
        factor = max(0.25, min(3.0, 2.0 ** float(recipe.exposure_ev)))
        out = ImageEnhance.Brightness(out).enhance(factor)
    if abs(recipe.contrast) > 1e-2:
        factor = max(0.2, min(2.0, 1.0 + float(recipe.contrast) / 100.0))
        out = ImageEnhance.Contrast(out).enhance(factor)
    color_delta = float(recipe.saturation) + float(recipe.vibrance) * 0.5
    if abs(color_delta) > 1e-2:
        factor = max(0.0, min(2.0, 1.0 + color_delta / 100.0))
        out = ImageEnhance.Color(out).enhance(factor)

    return out


def _apply_slot_crop_and_fit(
    img: Image.Image,
    crop_json: dict[str, Any] | None,
    target_w_mm: float,
    target_h_mm: float,
) -> Image.Image:
    """Apply optional per-slot print crop and center-crop to match physical slot aspect ratio."""
    out = img
    if isinstance(crop_json, dict):
        w, h = out.size
        cx: float | None = None
        cy: float | None = None
        cw: float | None = None
        ch: float | None = None
        if {"x", "y", "w", "h"}.issubset(crop_json.keys()):
            cx, cy = float(crop_json["x"]), float(crop_json["y"])
            cw, ch = float(crop_json["w"]), float(crop_json["h"])
        elif {"crop_x", "crop_y", "crop_w", "crop_h"}.issubset(crop_json.keys()):
            cx, cy = float(crop_json["crop_x"]), float(crop_json["crop_y"])
            cw, ch = float(crop_json["crop_w"]), float(crop_json["crop_h"])
        elif {"left", "top", "right", "bottom"}.issubset(crop_json.keys()):
            cx, cy = float(crop_json["left"]), float(crop_json["top"])
            cw = float(crop_json["right"]) - cx
            ch = float(crop_json["bottom"]) - cy
        if cx is not None and cy is not None and cw is not None and ch is not None and cw > 0 and ch > 0:
            x1 = max(0, int(round(cx * w)))
            y1 = max(0, int(round(cy * h)))
            x2 = min(w, int(round((cx + cw) * w)))
            y2 = min(h, int(round((cy + ch) * h)))
            if x2 > x1 + 4 and y2 > y1 + 4:
                out = out.crop((x1, y1, x2, y2))

    # Center-crop to exact target aspect ratio so printed photos fill slots cleanly without stretch
    if target_w_mm > 0 and target_h_mm > 0:
        target_ratio = float(target_w_mm) / float(target_h_mm)
        cur_w, cur_h = out.size
        cur_ratio = float(cur_w) / float(max(cur_h, 1))
        if cur_ratio > target_ratio * 1.005:
            new_w = max(1, int(round(cur_h * target_ratio)))
            left = (cur_w - new_w) // 2
            out = out.crop((left, 0, left + new_w, cur_h))
        elif cur_ratio < target_ratio * 0.995:
            new_h = max(1, int(round(cur_w / target_ratio)))
            top = (cur_h - new_h) // 2
            out = out.crop((0, top, cur_w, top + new_h))

    return out


def _resolve_slot_image(
    db: Database,
    config: BootstrapConfig,
    slot: PhotoBookSlotOut,
    box_w_mm: float,
    box_h_mm: float,
) -> Image.Image | None:
    """Resolve full-res slot image strictly O_RDONLY (accepted variant or original) + edits."""
    if slot.asset_id is None:
        return None

    src_path: Path | None = None
    recipe: ParametricRecipe | None = None

    with db.read_conn() as rconn:
        if slot.variant_id is not None:
            vrow = rconn.execute(
                "SELECT rel_path FROM asset_variants WHERE id = ? AND asset_id = ?",
                (slot.variant_id, slot.asset_id),
            ).fetchone()
            if vrow is not None:
                cand = config.variants_dir / str(vrow["rel_path"])
                if cand.is_file():
                    src_path = cand

        if src_path is None:
            arow = rconn.execute(
                """
                SELECT a.rel_path, l.root_path
                FROM assets a
                JOIN libraries l ON l.id = a.library_id
                WHERE a.id = ?
                """,
                (slot.asset_id,),
            ).fetchone()
            if arow is not None:
                cand = Path(str(arow["root_path"])).expanduser().resolve() / str(arow["rel_path"])
                if cand.is_file():
                    src_path = cand

        active_stack = get_active_edit_stack(rconn, slot.asset_id)
        if active_stack is not None:
            recipe = active_stack.recipe

    if src_path is None:
        return None

    img = _load_image_readonly(src_path)
    img = _apply_parametric_recipe(img, recipe)
    img = _apply_slot_crop_and_fit(img, slot.crop_json, box_w_mm, box_h_mm)
    return img


def _render_pdf_book(
    db: Database,
    config: BootstrapConfig,
    book: PhotoBookDetailOut,
    final_path: Path,
) -> int:
    full_w_mm = book.page_width_mm + 2.0 * book.bleed_mm
    full_h_mm = book.page_height_mm + 2.0 * book.bleed_mm
    page_w_pt = full_w_mm * mm
    page_h_pt = full_h_mm * mm

    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = final_path.parent / f".tmp.{final_path.stem}.{os.getpid()}.{threading.get_ident()}.pdf"

    spreads: list[PhotoBookSpreadOut] = list(book.spreads)
    if not spreads:
        spreads = [
            PhotoBookSpreadOut(
                id=0,
                book_id=book.id,
                spread_index=0,
                template="title",
                chapter_title=book.title,
                caption=book.subtitle,
                slots=[],
            )
        ]

    try:
        c = rl_canvas.Canvas(str(tmp_path), pagesize=(page_w_pt, page_h_pt))
        c.setTitle(book.title)
        c.setCreator("Mirrormere")

        for spread in spreads:
            # Gallery paper background
            c.setFillColor(HexColor(_PAPER_BG_HEX))
            c.rect(0, 0, page_w_pt, page_h_pt, stroke=0, fill=1)

            boxes = get_template_slot_boxes_mm(
                spread.template,
                book.page_width_mm,
                book.page_height_mm,
                book.bleed_mm,
            )

            slot_by_idx = {s.slot_index: s for s in spread.slots}

            # Draw photos into exact mm print boxes
            for idx, (bx, by, bw, bh) in enumerate(boxes):
                slot = slot_by_idx.get(idx)
                if slot is None or slot.asset_id is None:
                    continue
                rendered = _resolve_slot_image(db, config, slot, bw, bh)
                if rendered is None:
                    continue
                img_buf = io.BytesIO()
                rendered.save(img_buf, format="JPEG", quality=94)
                img_buf.seek(0)
                y_pdf_pt = (full_h_mm - by - bh) * mm
                c.drawImage(
                    ImageReader(img_buf),
                    bx * mm,
                    y_pdf_pt,
                    width=bw * mm,
                    height=bh * mm,
                    preserveAspectRatio=False,
                    mask="auto",
                )

                if slot.caption and spread.template not in ("cover", "1up_full_bleed"):
                    c.setFillColor(HexColor(_INK_MUTED_HEX))
                    c.setFont("Helvetica", 8.5)
                    cap_y = max((book.bleed_mm + 4.0) * mm, y_pdf_pt - 4.0 * mm)
                    c.drawString(bx * mm, cap_y, slot.caption.strip()[:120])

            # Template-specific typography
            if spread.template == "cover":
                band_h = 34.0 * mm
                c.setFillColor(HexColor("#111318"))
                c.setFillAlpha(0.72)
                c.rect(0, book.bleed_mm * mm, page_w_pt, band_h, stroke=0, fill=1)
                c.setFillAlpha(1.0)
                c.setFillColor(HexColor("#FFFFFF"))
                c.setFont("Helvetica-Bold", 24)
                c.drawCentredString(page_w_pt / 2.0, (book.bleed_mm + 18.0) * mm, book.title[:90])
                sub = book.subtitle or spread.caption
                if sub:
                    c.setFont("Helvetica", 12)
                    c.drawCentredString(page_w_pt / 2.0, (book.bleed_mm + 8.5) * mm, sub.strip()[:120])
            elif spread.template == "title":
                c.setFillColor(HexColor(_INK_DARK_HEX))
                c.setFont("Helvetica-Bold", 28)
                c.drawCentredString(page_w_pt / 2.0, page_h_pt * 0.62, book.title[:90])
                if book.subtitle:
                    c.setFillColor(HexColor(_INK_MUTED_HEX))
                    c.setFont("Helvetica", 14)
                    c.drawCentredString(page_w_pt / 2.0, page_h_pt * 0.53, book.subtitle[:120])
                arc = book.narrative_arc_summary or spread.caption
                if arc:
                    c.setFillColor(HexColor(_INK_MUTED_HEX))
                    c.setFont("Helvetica-Oblique", 10.5)
                    c.drawCentredString(page_w_pt / 2.0, page_h_pt * 0.42, arc.strip()[:140])
            elif spread.template == "chapter_opener":
                left_x = (book.bleed_mm + 14.0) * mm
                c.setFillColor(HexColor(_INK_DARK_HEX))
                c.setFont("Helvetica-Bold", 20)
                ch_title = spread.chapter_title or f"Chapter {spread.spread_index + 1}"
                c.drawString(left_x, page_h_pt * 0.60, ch_title[:60])
                if spread.caption:
                    c.setFillColor(HexColor(_INK_MUTED_HEX))
                    c.setFont("Helvetica", 10.5)
                    c.drawString(left_x, page_h_pt * 0.52, spread.caption.strip()[:90])
            else:
                if spread.chapter_title:
                    c.setFillColor(HexColor(_INK_DARK_HEX))
                    c.setFont("Helvetica-Bold", 10)
                    c.drawString(
                        (book.bleed_mm + 12.0) * mm,
                        (full_h_mm - book.bleed_mm - 7.5) * mm,
                        spread.chapter_title.strip()[:80],
                    )
                if spread.caption:
                    c.setFillColor(HexColor(_INK_MUTED_HEX))
                    c.setFont("Helvetica", 9)
                    c.drawCentredString(
                        page_w_pt / 2.0,
                        (book.bleed_mm + 5.0) * mm,
                        spread.caption.strip()[:140],
                    )

            c.showPage()

        c.save()
        os.replace(tmp_path, final_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise

    return len(spreads)


def _render_spread_jpegs_zip(
    db: Database,
    config: BootstrapConfig,
    book: PhotoBookDetailOut,
    final_zip_path: Path,
) -> int:
    full_w_mm = book.page_width_mm + 2.0 * book.bleed_mm
    full_h_mm = book.page_height_mm + 2.0 * book.bleed_mm
    px_per_mm = _PRINT_DPI / _MM_PER_INCH
    canvas_w = max(320, int(round(full_w_mm * px_per_mm)))
    canvas_h = max(240, int(round(full_h_mm * px_per_mm)))

    spreads: list[PhotoBookSpreadOut] = list(book.spreads)
    if not spreads:
        spreads = [
            PhotoBookSpreadOut(
                id=0,
                book_id=book.id,
                spread_index=0,
                template="title",
                chapter_title=book.title,
                caption=book.subtitle,
                slots=[],
            )
        ]

    final_zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = final_zip_path.parent / f".tmp.{final_zip_path.stem}.{os.getpid()}.{threading.get_ident()}.zip"
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for page_idx, spread in enumerate(spreads, start=1):
                page = Image.new("RGB", (canvas_w, canvas_h), color=(250, 249, 246))
                draw = ImageDraw.Draw(page)
                boxes = get_template_slot_boxes_mm(
                    spread.template,
                    book.page_width_mm,
                    book.page_height_mm,
                    book.bleed_mm,
                )
                slot_by_idx = {s.slot_index: s for s in spread.slots}

                for idx, (bx, by, bw, bh) in enumerate(boxes):
                    slot = slot_by_idx.get(idx)
                    if slot is None or slot.asset_id is None:
                        continue
                    rendered = _resolve_slot_image(db, config, slot, bw, bh)
                    if rendered is None:
                        continue
                    x_px = int(round(bx * px_per_mm))
                    y_px = int(round(by * px_per_mm))
                    w_px = max(1, int(round(bw * px_per_mm)))
                    h_px = max(1, int(round(bh * px_per_mm)))
                    fitted = rendered.resize((w_px, h_px), Image.Resampling.LANCZOS)
                    page.paste(fitted, (x_px, y_px))

                if spread.template in ("cover", "title"):
                    font = ImageFont.load_default()
                    draw.text((int(canvas_w * 0.08), int(canvas_h * 0.88)), book.title[:80], fill=(30, 34, 40), font=font)

                jpg_buf = io.BytesIO()
                page.save(jpg_buf, format="JPEG", quality=92, dpi=(300, 300))
                zf.writestr(f"spread_{page_idx:03d}.jpg", jpg_buf.getvalue())

        os.replace(tmp_zip, final_zip_path)
    except Exception:
        if tmp_zip.exists():
            with contextlib.suppress(OSError):
                tmp_zip.unlink()
        raise

    return len(spreads)


def export_photo_book(
    db: Database,
    config: BootstrapConfig,
    book_id: int,
    req: BookExportRequest,
) -> BookExportResult:
    """Export a photo book as a print-ready multi-page PDF or 300-DPI spread JPEGs ZIP archive.

    Reads originals strictly O_RDONLY (or accepted Nano Banana 3 variants in DATA_DIR/variants/).
    """
    with db.read_conn() as rconn:
        book = get_photo_book_detail(rconn, book_id)
    if book is None:
        raise ValueError(f"Photo book {book_id} not found")

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    book_exports_dir = config.data_dir / "exports" / "books" / str(book_id)

    if req.output_path:
        final_path = Path(req.output_path).expanduser().resolve()
    elif req.format == "spread_jpegs":
        final_path = book_exports_dir / f"book_{book_id}_{utc_stamp}_spreads.zip"
    else:
        final_path = book_exports_dir / f"book_{book_id}_{utc_stamp}.pdf"

    if req.format == "spread_jpegs":
        page_count = _render_spread_jpegs_zip(db, config, book, final_path)
    else:
        page_count = _render_pdf_book(db, config, book, final_path)

    with db.write_tx() as wconn:
        wconn.execute(
            """
            UPDATE photo_books
            SET status = 'exported',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (book_id,),
        )

    return BookExportResult(
        book_id=book.id,
        format=req.format,
        output_path=str(final_path),
        download_filename=final_path.name,
        page_count=page_count,
        byte_size=int(final_path.stat().st_size),
        dpi_warning_count=book.dpi_warning_count,
    )
