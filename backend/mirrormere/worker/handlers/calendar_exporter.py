"""Print-ready 300-DPI Photo Calendar PDF (ReportLab) & Spread JPEG ZIP exporter."""

from __future__ import annotations

import calendar as py_calendar
import contextlib
import io
import logging
import os
import threading
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import calendars as cal_q
from mirrormere.db.queries.edits_cloud import get_active_edit_stack
from mirrormere.models import ParametricRecipe
from mirrormere.worker.handlers.book_exporter import (
    _apply_parametric_recipe,
    _load_image_readonly,
)

logger = logging.getLogger(__name__)

_MM_PER_INCH = 25.4
_WEEKDAYS_SUNDAY = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
_WEEKDAYS_MONDAY = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


@dataclass(frozen=True, slots=True)
class _CalendarPalette:
    paper_hex: str
    paper_rgb: tuple[int, int, int]
    ink_hex: str
    ink_rgb: tuple[int, int, int]
    muted_hex: str
    muted_rgb: tuple[int, int, int]
    grid_line_hex: str
    grid_line_rgb: tuple[int, int, int]
    weekend_tint_hex: str
    weekend_tint_rgb: tuple[int, int, int]
    civic_hex: str
    civic_rgb: tuple[int, int, int]
    liturgical_hex: str
    liturgical_rgb: tuple[int, int, int]
    custom_hex: str
    custom_rgb: tuple[int, int, int]
    banner_hex: str
    banner_rgb: tuple[int, int, int]
    banner_fg_hex: str
    banner_fg_rgb: tuple[int, int, int]


_THEME_PALETTES: dict[str, _CalendarPalette] = {
    "editorial_paper": _CalendarPalette(
        paper_hex="#FAF9F6",
        paper_rgb=(250, 249, 246),
        ink_hex="#1F2328",
        ink_rgb=(31, 35, 40),
        muted_hex="#636C76",
        muted_rgb=(99, 108, 118),
        grid_line_hex="#DDD8CE",
        grid_line_rgb=(221, 216, 206),
        weekend_tint_hex="#F3EFE7",
        weekend_tint_rgb=(243, 239, 231),
        civic_hex="#2563EB",
        civic_rgb=(37, 99, 235),
        liturgical_hex="#B45309",
        liturgical_rgb=(180, 83, 9),
        custom_hex="#9A3412",
        custom_rgb=(154, 52, 18),
        banner_hex="#14161B",
        banner_rgb=(20, 22, 27),
        banner_fg_hex="#FFFFFF",
        banner_fg_rgb=(255, 255, 255),
    ),
    "classic_minimal": _CalendarPalette(
        paper_hex="#FFFFFF",
        paper_rgb=(255, 255, 255),
        ink_hex="#111827",
        ink_rgb=(17, 24, 39),
        muted_hex="#6B7280",
        muted_rgb=(107, 114, 128),
        grid_line_hex="#E5E7EB",
        grid_line_rgb=(229, 231, 235),
        weekend_tint_hex="#F9FAFB",
        weekend_tint_rgb=(249, 250, 251),
        civic_hex="#1E40AF",
        civic_rgb=(30, 64, 175),
        liturgical_hex="#92400E",
        liturgical_rgb=(146, 64, 14),
        custom_hex="#BE123C",
        custom_rgb=(190, 18, 60),
        banner_hex="#111827",
        banner_rgb=(17, 24, 39),
        banner_fg_hex="#FFFFFF",
        banner_fg_rgb=(255, 255, 255),
    ),
    "dark_gallery": _CalendarPalette(
        paper_hex="#111318",
        paper_rgb=(17, 19, 24),
        ink_hex="#F4F4F5",
        ink_rgb=(244, 244, 245),
        muted_hex="#A1A1AA",
        muted_rgb=(161, 161, 170),
        grid_line_hex="#272A34",
        grid_line_rgb=(39, 42, 52),
        weekend_tint_hex="#181B23",
        weekend_tint_rgb=(24, 27, 35),
        civic_hex="#60A5FA",
        civic_rgb=(96, 165, 250),
        liturgical_hex="#FBBF24",
        liturgical_rgb=(251, 191, 36),
        custom_hex="#FB7185",
        custom_rgb=(251, 113, 133),
        banner_hex="#090A0D",
        banner_rgb=(9, 10, 13),
        banner_fg_hex="#F4F4F5",
        banner_fg_rgb=(244, 244, 245),
    ),
}


def _fit_image_with_focal_point(
    img: Image.Image,
    *,
    target_w_mm: float,
    target_h_mm: float,
    crop_x: float = 0.5,
    crop_y: float = 0.5,
    zoom: float = 1.0,
) -> Image.Image:
    """Crop an image to match target aspect ratio centered around focal point (crop_x, crop_y) & zoom."""
    w, h = img.size
    if w <= 1 or h <= 1 or target_w_mm <= 0 or target_h_mm <= 0:
        return img

    target_ratio = float(target_w_mm) / float(target_h_mm)
    cur_ratio = float(w) / float(h)
    if cur_ratio > target_ratio:
        base_h = float(h)
        base_w = base_h * target_ratio
    else:
        base_w = float(w)
        base_h = base_w / target_ratio

    eff_zoom = max(1.0, min(4.0, float(zoom)))
    crop_w = max(4.0, base_w / eff_zoom)
    crop_h = max(4.0, base_h / eff_zoom)

    fx = max(0.0, min(1.0, float(crop_x)))
    fy = max(0.0, min(1.0, float(crop_y)))
    left = fx * w - crop_w / 2.0
    top = fy * h - crop_h / 2.0
    left = max(0.0, min(float(w) - crop_w, left))
    top = max(0.0, min(float(h) - crop_h, top))

    x1 = int(round(left))
    y1 = int(round(top))
    x2 = min(w, max(x1 + 1, int(round(left + crop_w))))
    y2 = min(h, max(y1 + 1, int(round(top + crop_h))))
    return img.crop((x1, y1, x2, y2))


def _resolve_edited_asset_image(
    db: Database,
    config: BootstrapConfig,
    asset_id: int | None,
    *,
    target_w_mm: float,
    target_h_mm: float,
    crop_x: float = 0.5,
    crop_y: float = 0.5,
    zoom: float = 1.0,
) -> Image.Image | None:
    """Load an asset strictly O_RDONLY, bake its non-destructive linear darkroom recipe, and focal-crop."""
    if asset_id is None:
        return None

    src_path: Path | None = None
    recipe: ParametricRecipe | None = None
    with db.read_conn() as rconn:
        arow = rconn.execute(
            """
            SELECT a.rel_path, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (int(asset_id),),
        ).fetchone()
        if arow is not None:
            cand = Path(str(arow["root_path"])).expanduser().resolve() / str(arow["rel_path"])
            if cand.is_file():
                src_path = cand
        stack = get_active_edit_stack(rconn, int(asset_id))
        if stack is not None:
            recipe = stack.recipe

    if src_path is None:
        return None

    img = _load_image_readonly(src_path)
    img = _apply_parametric_recipe(img, recipe, asset_id=int(asset_id), config=config, db=db)
    return _fit_image_with_focal_point(
        img,
        target_w_mm=target_w_mm,
        target_h_mm=target_h_mm,
        crop_x=crop_x,
        crop_y=crop_y,
        zoom=zoom,
    )


def _calendar_year_label(cal: cal_q.CalendarProjectOut) -> str:
    if cal.start_month == 1:
        return str(cal.year)
    return f"{cal.year} – {cal.year + 1}"


def _month_weeks(year: int, month: int, week_start: str) -> list[list[int]]:
    firstweekday = 6 if week_start == "sunday" else 0
    cal_obj = py_calendar.Calendar(firstweekday=firstweekday)
    return cal_obj.monthdayscalendar(year, month)


def _is_weekend_col(col_idx: int, week_start: str) -> bool:
    if week_start == "sunday":
        return col_idx in (0, 6)
    return col_idx in (5, 6)


def _truncate_text(text: str, max_chars: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 1)].rstrip() + "…"


def _load_pil_font(size_px: int, *, bold: bool = False) -> Any:
    candidates = (
        (
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/noto/NotoSans-Bold.ttf",
        )
        if bold
        else (
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/noto/NotoSans-Regular.ttf",
        )
    )
    for path_str in candidates:
        if Path(path_str).is_file():
            with contextlib.suppress(OSError):
                return ImageFont.truetype(path_str, max(8, int(size_px)))
    return ImageFont.load_default()


# ============================================================================
# ReportLab Vector PDF Renderer
# ============================================================================


def _draw_pdf_image(
    c: rl_canvas.Canvas,
    img: Image.Image,
    *,
    x_mm: float,
    y_pdf_mm: float,
    w_mm: float,
    h_mm: float,
    strip_icc: bool,
) -> None:
    buf = io.BytesIO()
    save_kwargs: dict[str, Any] = {"format": "JPEG", "quality": 94}
    if strip_icc:
        img = img.convert("RGB")
        save_kwargs["icc_profile"] = None
    img.save(buf, **save_kwargs)
    buf.seek(0)
    c.drawImage(
        ImageReader(buf),
        x_mm * mm,
        y_pdf_mm * mm,
        width=w_mm * mm,
        height=h_mm * mm,
        preserveAspectRatio=False,
        mask="auto",
    )


def _render_calendar_pdf(
    db: Database,
    config: BootstrapConfig,
    cal: cal_q.CalendarProjectOut,
    target_path: Path,
) -> int:
    fmt = cal_q.CALENDAR_FORMAT_SPECS[cal.format_preset]
    vendor = cal_q.CALENDAR_VENDOR_SPECS[cal.vendor_profile]
    pal = _THEME_PALETTES.get(cal.theme, _THEME_PALETTES["editorial_paper"])

    bleed = vendor.bleed_mm
    safe = vendor.safe_margin_mm
    full_w_mm = fmt.width_mm + 2.0 * bleed
    full_h_mm = fmt.height_mm + 2.0 * bleed
    page_w_pt = full_w_mm * mm
    page_h_pt = full_h_mm * mm

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".tmp.{target_path.stem}.{os.getpid()}.{threading.get_ident()}.pdf"
    page_count = 0

    try:
        c = rl_canvas.Canvas(str(tmp_path), pagesize=(page_w_pt, page_h_pt))
        c.setTitle(f"{cal.title} ({_calendar_year_label(cal)})")
        c.setCreator("Mirrormere Print Studio")

        # ---- Page 1: Cover Page ----
        c.setFillColor(HexColor(pal.paper_hex))
        c.rect(0, 0, page_w_pt, page_h_pt, stroke=0, fill=1)

        cover_aid = cal.cover_asset_id or next(
            (m.asset_id for m in cal.months if m.asset_id is not None), None
        )
        cover_img = _resolve_edited_asset_image(
            db,
            config,
            cover_aid,
            target_w_mm=full_w_mm,
            target_h_mm=full_h_mm,
            crop_x=cal.cover_crop_x,
            crop_y=cal.cover_crop_y,
            zoom=cal.cover_zoom,
        )
        if cover_img is not None:
            _draw_pdf_image(
                c,
                cover_img,
                x_mm=0.0,
                y_pdf_mm=0.0,
                w_mm=full_w_mm,
                h_mm=full_h_mm,
                strip_icc=vendor.strip_icc,
            )

        band_h_mm = max(36.0, fmt.height_mm * 0.14)
        c.setFillColor(HexColor(pal.banner_hex))
        c.setFillAlpha(0.78)
        c.rect(0, bleed * mm, page_w_pt, band_h_mm * mm, stroke=0, fill=1)
        c.setFillAlpha(1.0)

        c.setFillColor(HexColor(pal.banner_fg_hex))
        title_pt = 26 if fmt.width_mm >= 240 else 20
        c.setFont("Helvetica-Bold", title_pt)
        c.drawCentredString(
            page_w_pt / 2.0,
            (bleed + band_h_mm * 0.56) * mm,
            _truncate_text(cal.title, 70),
        )
        c.setFont("Helvetica", max(11, title_pt - 11))
        c.drawCentredString(
            page_w_pt / 2.0,
            (bleed + band_h_mm * 0.24) * mm,
            _calendar_year_label(cal),
        )
        c.showPage()
        page_count += 1

        # ---- Pages 2..13: 12 Monthly Spreads ----
        photo_h_mm = fmt.height_mm * fmt.photo_height_ratio + bleed
        grid_zone_h_mm = full_h_mm - photo_h_mm
        weekday_labels = _WEEKDAYS_SUNDAY if cal.week_start == "sunday" else _WEEKDAYS_MONDAY
        is_compact = fmt.height_mm < 200.0

        for slot in cal.months:
            c.setFillColor(HexColor(pal.paper_hex))
            c.rect(0, 0, page_w_pt, page_h_pt, stroke=0, fill=1)

            # Top full-bleed edited photo panel
            month_img = _resolve_edited_asset_image(
                db,
                config,
                slot.asset_id,
                target_w_mm=full_w_mm,
                target_h_mm=photo_h_mm,
                crop_x=slot.crop_x,
                crop_y=slot.crop_y,
                zoom=slot.zoom,
            )
            if month_img is not None:
                _draw_pdf_image(
                    c,
                    month_img,
                    x_mm=0.0,
                    y_pdf_mm=grid_zone_h_mm,
                    w_mm=full_w_mm,
                    h_mm=photo_h_mm,
                    strip_icc=vendor.strip_icc,
                )
            else:
                c.setFillColor(HexColor(pal.weekend_tint_hex))
                c.rect(0, grid_zone_h_mm * mm, page_w_pt, photo_h_mm * mm, stroke=0, fill=1)

            # Subtle fold / divider hairline between photo and calendar grid
            c.setStrokeColor(HexColor(pal.grid_line_hex))
            c.setLineWidth(0.6)
            c.line(0, grid_zone_h_mm * mm, page_w_pt, grid_zone_h_mm * mm)

            # Bottom Calendar Grid inside trim + safe margin
            margin_x = bleed + max(safe, 8.0)
            margin_bottom = bleed + max(safe, 6.0)
            header_band_mm = 11.0 if is_compact else 16.0
            weekday_band_mm = 5.5 if is_compact else 7.5
            grid_top_mm = grid_zone_h_mm - (4.0 if is_compact else 7.0)
            grid_left_mm = margin_x
            grid_w_mm = full_w_mm - 2.0 * margin_x

            # Month + Year vector header
            month_name = py_calendar.month_name[slot.month]
            header_y_mm = grid_top_mm - (header_band_mm * 0.65)
            c.setFillColor(HexColor(pal.ink_hex))
            c.setFont("Helvetica-Bold", 14 if is_compact else 20)
            c.drawString(grid_left_mm * mm, header_y_mm * mm, f"{month_name} {slot.year}")

            caption_line = (slot.caption or slot.title or "").strip()
            if caption_line:
                c.setFillColor(HexColor(pal.muted_hex))
                c.setFont("Helvetica-Oblique", 7.5 if is_compact else 9.5)
                c.drawRightString(
                    (grid_left_mm + grid_w_mm) * mm,
                    (header_y_mm + 0.8) * mm,
                    _truncate_text(caption_line, 68),
                )

            # Weekday headers
            col_w_mm = grid_w_mm / 7.0
            wd_top_mm = grid_top_mm - header_band_mm
            wd_text_y_mm = wd_top_mm - weekday_band_mm * 0.65
            c.setFillColor(HexColor(pal.muted_hex))
            c.setFont("Helvetica-Bold", 6.5 if is_compact else 8.5)
            for col_i, wd_name in enumerate(weekday_labels):
                cx = grid_left_mm + col_i * col_w_mm + col_w_mm * 0.5
                c.drawCentredString(cx * mm, wd_text_y_mm * mm, wd_name)

            # Ruled day cells
            weeks = _month_weeks(slot.year, slot.month, cal.week_start)
            num_rows = max(4, len(weeks))
            cells_top_mm = wd_top_mm - weekday_band_mm
            cells_h_mm = max(25.0, cells_top_mm - margin_bottom)
            row_h_mm = cells_h_mm / float(num_rows)

            events_map = cal_q.get_month_events_map(
                slot.year,
                slot.month,
                holidays_country=cal.holidays_country,
                include_liturgical=cal.include_liturgical,
                custom_events=cal.custom_events,
            )

            day_font_pt = 8.0 if is_compact else 11.0
            ev_font_pt = 5.4 if is_compact else 6.8
            ev_line_mm = 2.4 if is_compact else 3.2
            max_ev_chars = 15 if is_compact else 21

            for r_idx, week in enumerate(weeks):
                cell_bottom_mm = cells_top_mm - (r_idx + 1) * row_h_mm
                for col_i, day_num in enumerate(week):
                    cell_x_mm = grid_left_mm + col_i * col_w_mm
                    # Subtle weekend tint
                    if _is_weekend_col(col_i, cal.week_start):
                        c.setFillColor(HexColor(pal.weekend_tint_hex))
                        c.rect(
                            cell_x_mm * mm,
                            cell_bottom_mm * mm,
                            col_w_mm * mm,
                            row_h_mm * mm,
                            stroke=0,
                            fill=1,
                        )
                    # Cell border
                    c.setStrokeColor(HexColor(pal.grid_line_hex))
                    c.setLineWidth(0.45)
                    c.rect(
                        cell_x_mm * mm,
                        cell_bottom_mm * mm,
                        col_w_mm * mm,
                        row_h_mm * mm,
                        stroke=1,
                        fill=0,
                    )
                    if day_num <= 0:
                        continue

                    day_events = events_map.get(day_num, [])
                    has_highlight = any(e["kind"] in ("custom", "liturgical") or e["is_holy_day"] for e in day_events)
                    c.setFillColor(
                        HexColor(pal.custom_hex if has_highlight else pal.ink_hex)
                    )
                    c.setFont("Helvetica-Bold", day_font_pt)
                    num_y_mm = cell_bottom_mm + row_h_mm - (3.6 if is_compact else 4.8)
                    c.drawString((cell_x_mm + 1.6) * mm, num_y_mm * mm, str(day_num))

                    # Draw holiday & custom family milestone labels inside day cell
                    ev_y_mm = num_y_mm - (2.8 if is_compact else 3.8)
                    max_lines = 2 if is_compact else 3
                    for ev in day_events[:max_lines]:
                        if ev_y_mm < cell_bottom_mm + 1.2:
                            break
                        ev_kind = ev["kind"]
                        if ev_kind == "custom":
                            ev_col = ev.get("color") or pal.custom_hex
                        elif ev_kind == "liturgical":
                            ev_col = pal.liturgical_hex
                        else:
                            ev_col = pal.civic_hex
                        with contextlib.suppress(Exception):
                            c.setFillColor(HexColor(ev_col))
                        # Tiny accent dot + label
                        c.circle((cell_x_mm + 2.3) * mm, (ev_y_mm + 0.7) * mm, 0.7 * mm, stroke=0, fill=1)
                        c.setFont("Helvetica-Bold" if ev["is_holy_day"] or ev_kind == "custom" else "Helvetica", ev_font_pt)
                        c.drawString(
                            (cell_x_mm + 3.8) * mm,
                            ev_y_mm * mm,
                            _truncate_text(str(ev["label"]), max_ev_chars),
                        )
                        ev_y_mm -= ev_line_mm

            c.showPage()
            page_count += 1

        c.save()
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise

    return page_count


# ============================================================================
# 300-DPI Spread JPEG ZIP Renderer
# ============================================================================


def _render_calendar_jpeg_zip(
    db: Database,
    config: BootstrapConfig,
    cal: cal_q.CalendarProjectOut,
    target_zip_path: Path,
    *,
    dpi: int = 300,
) -> int:
    fmt = cal_q.CALENDAR_FORMAT_SPECS[cal.format_preset]
    vendor = cal_q.CALENDAR_VENDOR_SPECS[cal.vendor_profile]
    pal = _THEME_PALETTES.get(cal.theme, _THEME_PALETTES["editorial_paper"])

    eff_dpi = max(72, min(600, int(dpi)))
    bleed = vendor.bleed_mm
    safe = vendor.safe_margin_mm
    full_w_mm = fmt.width_mm + 2.0 * bleed
    full_h_mm = fmt.height_mm + 2.0 * bleed
    px_per_mm = eff_dpi / _MM_PER_INCH
    canvas_w = max(320, int(round(full_w_mm * px_per_mm)))
    canvas_h = max(240, int(round(full_h_mm * px_per_mm)))

    target_zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = (
        target_zip_path.parent
        / f".tmp.{target_zip_path.stem}.{os.getpid()}.{threading.get_ident()}.zip"
    )

    scale = eff_dpi / 300.0
    is_compact = fmt.height_mm < 200.0
    font_cover_title = _load_pil_font(int(round((92 if not is_compact else 64) * scale)), bold=True)
    font_cover_sub = _load_pil_font(int(round((48 if not is_compact else 36) * scale)), bold=False)
    font_month = _load_pil_font(int(round((68 if not is_compact else 48) * scale)), bold=True)
    font_caption = _load_pil_font(int(round((32 if not is_compact else 24) * scale)), bold=False)
    font_weekday = _load_pil_font(int(round((30 if not is_compact else 22) * scale)), bold=True)
    font_day = _load_pil_font(int(round((40 if not is_compact else 28) * scale)), bold=True)
    font_event = _load_pil_font(int(round((24 if not is_compact else 18) * scale)), bold=False)

    weekday_labels = _WEEKDAYS_SUNDAY if cal.week_start == "sunday" else _WEEKDAYS_MONDAY
    page_count = 0

    def _save_page_bytes(im: Image.Image) -> bytes:
        buf = io.BytesIO()
        save_kw: dict[str, Any] = {
            "format": "JPEG",
            "quality": 92,
            "dpi": (eff_dpi, eff_dpi),
        }
        if vendor.strip_icc:
            save_kw["icc_profile"] = None
        im.save(buf, **save_kw)
        return buf.getvalue()

    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # Cover JPEG
            cover_page = Image.new("RGB", (canvas_w, canvas_h), color=pal.paper_rgb)
            cover_aid = cal.cover_asset_id or next(
                (m.asset_id for m in cal.months if m.asset_id is not None), None
            )
            cover_img = _resolve_edited_asset_image(
                db,
                config,
                cover_aid,
                target_w_mm=full_w_mm,
                target_h_mm=full_h_mm,
                crop_x=cal.cover_crop_x,
                crop_y=cal.cover_crop_y,
                zoom=cal.cover_zoom,
            )
            if cover_img is not None:
                cover_page.paste(cover_img.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS), (0, 0))

            cdraw = ImageDraw.Draw(cover_page, "RGBA")
            band_h_px = int(round(max(36.0, fmt.height_mm * 0.14) * px_per_mm))
            bleed_px = int(round(bleed * px_per_mm))
            band_y1 = canvas_h - bleed_px - band_h_px
            band_y2 = canvas_h - bleed_px
            cdraw.rectangle(
                [(0, band_y1), (canvas_w, band_y2)],
                fill=(*pal.banner_rgb, 200),
            )
            cdraw.text(
                (canvas_w // 2, band_y1 + int(band_h_px * 0.34)),
                _truncate_text(cal.title, 70),
                fill=pal.banner_fg_rgb,
                font=font_cover_title,
                anchor="mm",
            )
            cdraw.text(
                (canvas_w // 2, band_y1 + int(band_h_px * 0.72)),
                _calendar_year_label(cal),
                fill=pal.banner_fg_rgb,
                font=font_cover_sub,
                anchor="mm",
            )
            zf.writestr("00_cover.jpg", _save_page_bytes(cover_page))
            page_count += 1

            # 12 Monthly JPEGs
            photo_h_mm = fmt.height_mm * fmt.photo_height_ratio + bleed
            photo_h_px = max(1, int(round(photo_h_mm * px_per_mm)))
            margin_x_px = int(round((bleed + max(safe, 8.0)) * px_per_mm))
            margin_b_px = int(round((bleed + max(safe, 6.0)) * px_per_mm))
            header_h_px = int(round((11.0 if is_compact else 16.0) * px_per_mm))
            wd_h_px = int(round((5.5 if is_compact else 7.5) * px_per_mm))
            top_pad_px = int(round((4.0 if is_compact else 7.0) * px_per_mm))

            for idx, slot in enumerate(cal.months, start=1):
                page = Image.new("RGB", (canvas_w, canvas_h), color=pal.paper_rgb)
                month_img = _resolve_edited_asset_image(
                    db,
                    config,
                    slot.asset_id,
                    target_w_mm=full_w_mm,
                    target_h_mm=photo_h_mm,
                    crop_x=slot.crop_x,
                    crop_y=slot.crop_y,
                    zoom=slot.zoom,
                )
                if month_img is not None:
                    page.paste(
                        month_img.resize((canvas_w, photo_h_px), Image.Resampling.LANCZOS),
                        (0, 0),
                    )
                else:
                    ImageDraw.Draw(page).rectangle([(0, 0), (canvas_w, photo_h_px)], fill=pal.weekend_tint_rgb)

                draw = ImageDraw.Draw(page)
                draw.line([(0, photo_h_px), (canvas_w, photo_h_px)], fill=pal.grid_line_rgb, width=max(1, int(2 * scale)))

                grid_left = margin_x_px
                grid_right = canvas_w - margin_x_px
                grid_w = max(70, grid_right - grid_left)
                header_y = photo_h_px + top_pad_px

                month_name = py_calendar.month_name[slot.month]
                draw.text(
                    (grid_left, header_y + header_h_px // 2),
                    f"{month_name} {slot.year}",
                    fill=pal.ink_rgb,
                    font=font_month,
                    anchor="lm",
                )
                caption_line = (slot.caption or slot.title or "").strip()
                if caption_line:
                    draw.text(
                        (grid_right, header_y + header_h_px // 2),
                        _truncate_text(caption_line, 64),
                        fill=pal.muted_rgb,
                        font=font_caption,
                        anchor="rm",
                    )

                wd_y = header_y + header_h_px
                col_w = grid_w / 7.0
                for col_i, wd_name in enumerate(weekday_labels):
                    cx = int(round(grid_left + (col_i + 0.5) * col_w))
                    draw.text(
                        (cx, wd_y + wd_h_px // 2),
                        wd_name,
                        fill=pal.muted_rgb,
                        font=font_weekday,
                        anchor="mm",
                    )

                cells_top = wd_y + wd_h_px
                cells_bottom = canvas_h - margin_b_px
                weeks = _month_weeks(slot.year, slot.month, cal.week_start)
                num_rows = max(4, len(weeks))
                row_h = max(20.0, (cells_bottom - cells_top) / float(num_rows))

                events_map = cal_q.get_month_events_map(
                    slot.year,
                    slot.month,
                    holidays_country=cal.holidays_country,
                    include_liturgical=cal.include_liturgical,
                    custom_events=cal.custom_events,
                )

                for r_idx, week in enumerate(weeks):
                    cy1 = int(round(cells_top + r_idx * row_h))
                    cy2 = int(round(cells_top + (r_idx + 1) * row_h))
                    for col_i, day_num in enumerate(week):
                        cx1 = int(round(grid_left + col_i * col_w))
                        cx2 = int(round(grid_left + (col_i + 1) * col_w))
                        if _is_weekend_col(col_i, cal.week_start):
                            draw.rectangle([(cx1, cy1), (cx2, cy2)], fill=pal.weekend_tint_rgb)
                        draw.rectangle(
                            [(cx1, cy1), (cx2, cy2)],
                            outline=pal.grid_line_rgb,
                            width=max(1, int(round(1.5 * scale))),
                        )
                        if day_num <= 0:
                            continue
                        day_events = events_map.get(day_num, [])
                        has_hl = any(e["kind"] in ("custom", "liturgical") or e["is_holy_day"] for e in day_events)
                        pad_px = max(4, int(round(16 * scale)))
                        draw.text(
                            (cx1 + pad_px, cy1 + pad_px),
                            str(day_num),
                            fill=pal.custom_rgb if has_hl else pal.ink_rgb,
                            font=font_day,
                        )
                        ev_y = cy1 + pad_px + int(round((46 if not is_compact else 34) * scale))
                        ev_step = int(round((32 if not is_compact else 24) * scale))
                        for ev in day_events[:2]:
                            if ev_y + ev_step > cy2:
                                break
                            ev_rgb = (
                                pal.custom_rgb
                                if ev["kind"] == "custom"
                                else (pal.liturgical_rgb if ev["kind"] == "liturgical" else pal.civic_rgb)
                            )
                            draw.text(
                                (cx1 + pad_px, ev_y),
                                _truncate_text(str(ev["label"]), 18),
                                fill=ev_rgb,
                                font=font_event,
                            )
                            ev_y += ev_step

                zf.writestr(f"{idx:02d}_{slot.year:04d}-{slot.month:02d}.jpg", _save_page_bytes(page))
                page_count += 1

            preflight = [
                f"Mirrormere Photo Calendar Export ({cal.title} — {_calendar_year_label(cal)})",
                f"Format: {fmt.label} ({fmt.width_mm:.1f} x {fmt.height_mm:.1f} mm trim)",
                f"Vendor Profile: {vendor.label} ({vendor.bleed_mm:.3f} mm bleed, {vendor.safe_margin_mm:.2f} mm safe margin)",
                f"Resolution: {eff_dpi} DPI ({canvas_w} x {canvas_h} px per sheet)",
                f"Pages: {page_count} (Cover + 12 months)",
            ]
            zf.writestr("preflight.txt", "\n".join(preflight) + "\n")

        os.replace(tmp_zip, target_zip_path)
    except Exception:
        if tmp_zip.exists():
            with contextlib.suppress(OSError):
                tmp_zip.unlink()
        raise

    return page_count


def export_calendar_project(
    db: Database,
    config: BootstrapConfig,
    calendar_id: int,
    req: cal_q.CalendarExportRequest,
) -> cal_q.CalendarExportResult:
    """Export a calendar project as a 300-DPI print-ready PDF or JPEG ZIP into DATA_DIR/exports/calendars/{id}/."""
    with db.read_conn() as rconn:
        cal = cal_q.get_calendar(rconn, calendar_id)
    if cal is None:
        raise ValueError(f"Calendar {calendar_id} not found")

    utc_stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    export_dir = config.data_dir / "exports" / "calendars" / str(calendar_id)
    if req.format == "jpeg_zip":
        filename = f"calendar_{calendar_id}_{cal.year}_{cal.format_preset}_{utc_stamp}_jpegs.zip"
        final_path = export_dir / filename
        page_count = _render_calendar_jpeg_zip(db, config, cal, final_path, dpi=req.dpi)
    else:
        filename = f"calendar_{calendar_id}_{cal.year}_{cal.format_preset}_{utc_stamp}.pdf"
        final_path = export_dir / filename
        page_count = _render_calendar_pdf(db, config, cal, final_path)

    byte_size = final_path.stat().st_size
    return cal_q.CalendarExportResult(
        calendar_id=calendar_id,
        format=req.format,
        filename=filename,
        output_path=str(final_path),
        download_url=f"/api/calendars/{calendar_id}/exports/{filename}",
        page_count=page_count,
        byte_size=byte_size,
    )
