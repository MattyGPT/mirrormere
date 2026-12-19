"""Photo Book Builder CRUD, spread layout geometry, print DPI calculation & cloud curation persistence."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mirrormere.db.queries.collections import get_collection_assets
from mirrormere.models import (
    PhotoBookCreateRequest,
    PhotoBookDetailOut,
    PhotoBookSlotOut,
    PhotoBookSpreadOut,
    PhotoBookSummaryOut,
    PhotoBookUpdateRequest,
    SlotAssignRequest,
    SpreadCreateRequest,
    SpreadTemplate,
    SpreadUpdateRequest,
)

MM_PER_INCH = 25.4

_TEMPLATE_TO_SPREAD_TYPE: dict[str, str] = {
    "cover": "cover",
    "title": "title",
    "chapter_opener": "chapter_opener",
    "1up_full_bleed": "full_bleed",
    "2up_asymmetric": "content",
    "4up_grid": "content",
}

TEMPLATE_SLOT_COUNTS: dict[SpreadTemplate, int] = {
    "cover": 1,
    "title": 0,
    "chapter_opener": 1,
    "1up_full_bleed": 1,
    "2up_asymmetric": 2,
    "4up_grid": 4,
}


def get_template_slot_boxes_mm(
    template: str,
    page_width_mm: float,
    page_height_mm: float,
    bleed_mm: float = 3.0,
) -> list[tuple[float, float, float, float]]:
    """Return physical (x_mm, y_mm, width_mm, height_mm) print boxes for each slot on a spread.

    Shared between DPI calculation and the ReportLab PDF/JPEG spread exporter.
    """
    w = float(page_width_mm)
    h = float(page_height_mm)
    b = max(0.0, float(bleed_mm))
    margin = max(12.0, min(w, h) * 0.06)
    gutter = max(6.0, w * 0.025)

    if template == "title":
        return []
    if template == "cover":
        return [(0.0, 0.0, w + 2.0 * b, h + 2.0 * b)]
    if template == "1up_full_bleed":
        return [(0.0, 0.0, w + 2.0 * b, h + 2.0 * b)]
    if template == "chapter_opener":
        inner_w = max(20.0, (w - 2.0 * margin - gutter) * 0.62)
        inner_h = max(20.0, h - 2.0 * margin)
        return [(w - margin - inner_w + b, margin + b, inner_w, inner_h)]
    if template == "2up_asymmetric":
        usable_w = max(40.0, w - 2.0 * margin - gutter)
        usable_h = max(20.0, h - 2.0 * margin)
        left_w = usable_w * 0.62
        right_w = usable_w * 0.38
        return [
            (margin + b, margin + b, left_w, usable_h),
            (margin + left_w + gutter + b, margin + b, right_w, usable_h),
        ]
    if template == "4up_grid":
        cell_w = max(20.0, (w - 2.0 * margin - gutter) / 2.0)
        cell_h = max(20.0, (h - 2.0 * margin - gutter) / 2.0)
        return [
            (margin + b, margin + b, cell_w, cell_h),
            (margin + cell_w + gutter + b, margin + b, cell_w, cell_h),
            (margin + b, margin + cell_h + gutter + b, cell_w, cell_h),
            (margin + cell_w + gutter + b, margin + cell_h + gutter + b, cell_w, cell_h),
        ]
    return [(0.0, 0.0, w + 2.0 * b, h + 2.0 * b)]


def compute_effective_dpi(
    pixel_w: int | None,
    pixel_h: int | None,
    slot_w_mm: float,
    slot_h_mm: float,
    crop_json: dict[str, Any] | str | None = None,
) -> float | None:
    """Compute effective print DPI for an image placed into a physical mm slot."""
    if not pixel_w or not pixel_h or pixel_w <= 0 or pixel_h <= 0:
        return None
    if slot_w_mm <= 0.0 or slot_h_mm <= 0.0:
        return None

    crop_w = 1.0
    crop_h = 1.0
    if crop_json:
        parsed: Any = crop_json
        if isinstance(crop_json, str):
            try:
                parsed = json.loads(crop_json)
            except json.JSONDecodeError:
                parsed = None
        if isinstance(parsed, dict):
            if "w" in parsed and "h" in parsed:
                crop_w = max(0.05, min(1.0, float(parsed["w"])))
                crop_h = max(0.05, min(1.0, float(parsed["h"])))
            elif "crop_w" in parsed and "crop_h" in parsed:
                crop_w = max(0.05, min(1.0, float(parsed["crop_w"])))
                crop_h = max(0.05, min(1.0, float(parsed["crop_h"])))
            elif {"left", "right", "top", "bottom"}.issubset(parsed.keys()):
                crop_w = max(0.05, min(1.0, float(parsed["right"]) - float(parsed["left"])))
                crop_h = max(0.05, min(1.0, float(parsed["bottom"]) - float(parsed["top"])))

    eff_w_px = float(pixel_w) * crop_w
    eff_h_px = float(pixel_h) * crop_h
    slot_w_in = float(slot_w_mm) / MM_PER_INCH
    slot_h_in = float(slot_h_mm) / MM_PER_INCH

    dpi_x = eff_w_px / slot_w_in
    dpi_y = eff_h_px / slot_h_in
    return round(min(dpi_x, dpi_y), 1)


def _normalize_template(raw: str | None) -> SpreadTemplate:
    valid: set[str] = {
        "cover",
        "title",
        "chapter_opener",
        "1up_full_bleed",
        "2up_asymmetric",
        "4up_grid",
    }
    if raw in valid:
        return raw  # type: ignore[return-value]
    return "1up_full_bleed"


def _parse_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    return None


def _parse_palette(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(c) for c in parsed if c]
    except json.JSONDecodeError:
        pass
    return []


def _recompute_spread_palette(conn: sqlite3.Connection, spread_id: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT v.dominant_colors_json
        FROM photo_book_slots s
        JOIN vlm_annotations v ON v.asset_id = s.asset_id AND v.is_active = 1
        WHERE s.spread_id = ?
        ORDER BY s.slot_index ASC
        """,
        (spread_id,),
    ).fetchall()
    colors: list[str] = []
    for r in rows:
        for hex_col in _parse_palette(r["dominant_colors_json"]):
            if hex_col not in colors:
                colors.append(hex_col)
            if len(colors) >= 6:
                break
        if len(colors) >= 6:
            break
    conn.execute(
        """
        UPDATE photo_book_spreads
        SET dominant_palette_json = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (json.dumps(colors, separators=(",", ":")), spread_id),
    )
    return colors


def _hydrate_spread(
    conn: sqlite3.Connection,
    spread_row: sqlite3.Row,
    *,
    page_width_mm: float,
    page_height_mm: float,
    bleed_mm: float,
    min_print_dpi: int,
) -> PhotoBookSpreadOut:
    spread_id = int(spread_row["id"])
    template = _normalize_template(spread_row["layout_template_id"])
    boxes = get_template_slot_boxes_mm(template, page_width_mm, page_height_mm, bleed_mm)

    slot_rows = conn.execute(
        """
        SELECT
            s.id,
            s.spread_id,
            s.slot_index,
            s.asset_id,
            s.variant_id,
            s.crop_rect_json,
            s.caption,
            s.effective_dpi,
            a.filename,
            a.width AS asset_width,
            a.height AS asset_height,
            av.width AS variant_width,
            av.height AS variant_height
        FROM photo_book_slots s
        LEFT JOIN assets a ON a.id = s.asset_id
        LEFT JOIN asset_variants av ON av.id = s.variant_id
        WHERE s.spread_id = ?
        ORDER BY s.slot_index ASC
        """,
        (spread_id,),
    ).fetchall()

    slots: list[PhotoBookSlotOut] = []
    has_warning = False
    for sr in slot_rows:
        idx = int(sr["slot_index"])
        asset_id = int(sr["asset_id"]) if sr["asset_id"] is not None else None
        variant_id = int(sr["variant_id"]) if sr["variant_id"] is not None else None
        crop_dict = _parse_json_dict(sr["crop_rect_json"])

        src_w = sr["variant_width"] if variant_id is not None and sr["variant_width"] else sr["asset_width"]
        src_h = sr["variant_height"] if variant_id is not None and sr["variant_height"] else sr["asset_height"]

        if boxes:
            box = boxes[idx] if idx < len(boxes) else boxes[-1]
            eff_dpi = compute_effective_dpi(src_w, src_h, box[2], box[3], crop_dict)
        else:
            eff_dpi = None

        dpi_warn = eff_dpi is not None and eff_dpi < float(min_print_dpi)
        if dpi_warn:
            has_warning = True

        slots.append(
            PhotoBookSlotOut(
                id=int(sr["id"]),
                spread_id=spread_id,
                slot_index=idx,
                asset_id=asset_id,
                variant_id=variant_id,
                crop_json=crop_dict,
                caption=sr["caption"],
                micro_url=f"/media/proxy/{asset_id}/micro_320" if asset_id is not None else None,
                grid_url=f"/media/proxy/{asset_id}/grid_640" if asset_id is not None else None,
                variant_url=f"/media/variant/{variant_id}" if variant_id is not None else None,
                source_width=int(src_w) if src_w is not None else None,
                source_height=int(src_h) if src_h is not None else None,
                effective_dpi=eff_dpi,
                dpi_warning=dpi_warn,
                filename=str(sr["filename"]) if sr["filename"] is not None else None,
            )
        )

    keys = set(spread_row.keys())
    caption = (
        spread_row["caption"]
        if "caption" in keys and spread_row["caption"] is not None
        else spread_row["narrative_note"]
    )
    palette = _parse_palette(spread_row["dominant_palette_json"])

    return PhotoBookSpreadOut(
        id=spread_id,
        book_id=int(spread_row["book_id"]),
        spread_index=int(spread_row["spread_index"]),
        template=template,
        chapter_title=spread_row["chapter_title"],
        caption=caption,
        dominant_palette=palette,
        slots=slots,
        has_dpi_warning=has_warning,
    )


def get_photo_book_detail(conn: sqlite3.Connection, book_id: int) -> PhotoBookDetailOut | None:
    row = conn.execute("SELECT * FROM photo_books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        return None

    page_w = float(row["page_width_mm"])
    page_h = float(row["page_height_mm"])
    bleed = float(row["bleed_mm"])
    keys = set(row.keys())
    min_dpi = int(row["min_print_dpi"]) if "min_print_dpi" in keys and row["min_print_dpi"] else 240
    arc_summary = row["narrative_arc_summary"] if "narrative_arc_summary" in keys else None

    spread_rows = conn.execute(
        """
        SELECT * FROM photo_book_spreads
        WHERE book_id = ?
        ORDER BY spread_index ASC, id ASC
        """,
        (book_id,),
    ).fetchall()

    spreads = [
        _hydrate_spread(
            conn,
            sr,
            page_width_mm=page_w,
            page_height_mm=page_h,
            bleed_mm=bleed,
            min_print_dpi=min_dpi,
        )
        for sr in spread_rows
    ]

    slot_count = 0
    dpi_warning_count = 0
    cover_url: str | None = None
    for sp in spreads:
        for sl in sp.slots:
            if sl.asset_id is not None:
                slot_count += 1
                if cover_url is None:
                    cover_url = sl.variant_url or sl.grid_url or sl.micro_url
            if sl.dpi_warning:
                dpi_warning_count += 1

    return PhotoBookDetailOut(
        id=int(row["id"]),
        title=str(row["title"]),
        subtitle=row["subtitle"],
        page_width_mm=page_w,
        page_height_mm=page_h,
        bleed_mm=bleed,
        min_print_dpi=min_dpi,
        source_collection_id=(
            int(row["collection_id"]) if row["collection_id"] is not None else None
        ),
        narrative_arc_summary=arc_summary,
        spread_count=len(spreads),
        slot_count=slot_count,
        dpi_warning_count=dpi_warning_count,
        cover_url=cover_url,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        spreads=spreads,
    )


def list_photo_books(conn: sqlite3.Connection) -> list[PhotoBookSummaryOut]:
    rows = conn.execute(
        "SELECT id FROM photo_books ORDER BY updated_at DESC, id DESC"
    ).fetchall()
    items: list[PhotoBookSummaryOut] = []
    for r in rows:
        detail = get_photo_book_detail(conn, int(r["id"]))
        if detail is not None:
            data = detail.model_dump(exclude={"spreads"})
            items.append(PhotoBookSummaryOut(**data))
    return items


def _touch_book(conn: sqlite3.Connection, book_id: int) -> None:
    conn.execute(
        "UPDATE photo_books SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
        (book_id,),
    )


def create_photo_book(
    conn: sqlite3.Connection,
    req: PhotoBookCreateRequest,
) -> PhotoBookDetailOut:
    """Create a photo book, optionally seeding initial cover + content spreads from a collection."""
    cur = conn.execute(
        """
        INSERT INTO photo_books (
            title, subtitle, collection_id, page_width_mm, page_height_mm,
            bleed_mm, target_dpi, min_print_dpi, narrative_arc_summary
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            req.title.strip(),
            req.subtitle,
            req.source_collection_id,
            float(req.page_width_mm),
            float(req.page_height_mm),
            float(req.bleed_mm),
            max(300, int(req.min_print_dpi)),
            int(req.min_print_dpi),
            req.narrative_arc_summary,
        ),
    )
    book_id = int(cur.fetchone()["id"])

    # Always start with a cover spread; if explicit asset_ids or source_collection_id provided,
    # seed curated photos across cover + content spreads.
    seed_asset_ids: list[int] = []
    if req.asset_ids:
        deduped_req_ids = list(dict.fromkeys(int(aid) for aid in req.asset_ids))
        placeholders = ",".join("?" for _ in deduped_req_ids)
        active_rows = conn.execute(
            f"""
            SELECT id FROM assets
            WHERE id IN ({placeholders})
              AND status = 'active'
            """,
            deduped_req_ids,
        ).fetchall()
        active_set = {int(r["id"]) for r in active_rows}
        seed_asset_ids = [aid for aid in deduped_req_ids if aid in active_set]
    elif req.source_collection_id is not None:
        col_page = get_collection_assets(conn, req.source_collection_id, limit=24)
        if col_page is not None:
            seed_asset_ids = [item.id for item in col_page.items]

    cover_id = _insert_spread_row(
        conn,
        book_id=book_id,
        spread_index=0,
        template="cover",
        chapter_title=req.title.strip(),
        caption=req.subtitle,
    )
    if seed_asset_ids:
        upsert_slot(
            conn,
            book_id,
            cover_id,
            SlotAssignRequest(slot_index=0, asset_id=seed_asset_ids[0]),
        )
        idx = 1
        spread_num = 1
        while idx < len(seed_asset_ids):
            remaining = len(seed_asset_ids) - idx
            if remaining >= 4:
                tpl: SpreadTemplate = "4up_grid"
                take = 4
            elif remaining >= 2:
                tpl = "2up_asymmetric"
                take = 2
            else:
                tpl = "1up_full_bleed"
                take = 1
            sp_id = _insert_spread_row(
                conn,
                book_id=book_id,
                spread_index=spread_num,
                template=tpl,
                chapter_title=None,
                caption=None,
            )
            for slot_i, aid in enumerate(seed_asset_ids[idx : idx + take]):
                upsert_slot(conn, book_id, sp_id, SlotAssignRequest(slot_index=slot_i, asset_id=aid))
            idx += take
            spread_num += 1

    detail = get_photo_book_detail(conn, book_id)
    assert detail is not None
    return detail


def update_photo_book(
    conn: sqlite3.Connection,
    book_id: int,
    patch: PhotoBookUpdateRequest,
) -> PhotoBookDetailOut | None:
    if conn.execute("SELECT 1 FROM photo_books WHERE id = ?", (book_id,)).fetchone() is None:
        return None

    fields = patch.model_fields_set
    assignments: list[str] = []
    params: list[Any] = []
    for attr, col in (
        ("title", "title"),
        ("subtitle", "subtitle"),
        ("page_width_mm", "page_width_mm"),
        ("page_height_mm", "page_height_mm"),
        ("bleed_mm", "bleed_mm"),
        ("min_print_dpi", "min_print_dpi"),
        ("narrative_arc_summary", "narrative_arc_summary"),
    ):
        if attr in fields:
            val = getattr(patch, attr)
            if attr == "title" and val is not None:
                val = val.strip()
            assignments.append(f"{col} = ?")
            params.append(val)

    if assignments:
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
        params.append(book_id)
        conn.execute(f"UPDATE photo_books SET {', '.join(assignments)} WHERE id = ?", params)

    return get_photo_book_detail(conn, book_id)


def delete_photo_book(conn: sqlite3.Connection, book_id: int) -> bool:
    cur = conn.execute("DELETE FROM photo_books WHERE id = ?", (book_id,))
    return cur.rowcount > 0


def _insert_spread_row(
    conn: sqlite3.Connection,
    *,
    book_id: int,
    spread_index: int,
    template: SpreadTemplate,
    chapter_title: str | None,
    caption: str | None,
) -> int:
    spread_type = _TEMPLATE_TO_SPREAD_TYPE.get(template, "content")
    cur = conn.execute(
        """
        INSERT INTO photo_book_spreads (
            book_id, spread_index, spread_type, layout_template_id,
            chapter_title, caption, narrative_note, dominant_palette_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, '[]')
        RETURNING id
        """,
        (book_id, spread_index, spread_type, template, chapter_title, caption, caption),
    )
    return int(cur.fetchone()["id"])


def _renumber_spreads(conn: sqlite3.Connection, book_id: int, ordered_ids: list[int]) -> None:
    # Offset by +100000 first to satisfy UNIQUE(book_id, spread_index) during reorder
    for idx, sid in enumerate(ordered_ids):
        conn.execute(
            "UPDATE photo_book_spreads SET spread_index = ? WHERE id = ? AND book_id = ?",
            (100_000 + idx, sid, book_id),
        )
    for idx, sid in enumerate(ordered_ids):
        conn.execute(
            """
            UPDATE photo_book_spreads
            SET spread_index = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ? AND book_id = ?
            """,
            (idx, sid, book_id),
        )


def add_spread(
    conn: sqlite3.Connection,
    book_id: int,
    req: SpreadCreateRequest,
) -> PhotoBookDetailOut | None:
    if conn.execute("SELECT 1 FROM photo_books WHERE id = ?", (book_id,)).fetchone() is None:
        return None

    existing_ids = [
        int(r["id"])
        for r in conn.execute(
            "SELECT id FROM photo_book_spreads WHERE book_id = ? ORDER BY spread_index ASC, id ASC",
            (book_id,),
        ).fetchall()
    ]
    temp_index = 200_000 + len(existing_ids)
    new_id = _insert_spread_row(
        conn,
        book_id=book_id,
        spread_index=temp_index,
        template=req.template,
        chapter_title=req.chapter_title,
        caption=req.caption,
    )

    if req.insert_index is None or req.insert_index >= len(existing_ids):
        ordered = [*existing_ids, new_id]
    else:
        pos = max(0, int(req.insert_index))
        ordered = [*existing_ids[:pos], new_id, *existing_ids[pos:]]

    _renumber_spreads(conn, book_id, ordered)
    _touch_book(conn, book_id)
    return get_photo_book_detail(conn, book_id)


def update_spread(
    conn: sqlite3.Connection,
    book_id: int,
    spread_id: int,
    patch: SpreadUpdateRequest,
) -> PhotoBookDetailOut | None:
    row = conn.execute(
        "SELECT id FROM photo_book_spreads WHERE id = ? AND book_id = ?",
        (spread_id, book_id),
    ).fetchone()
    if row is None:
        return None

    fields = patch.model_fields_set
    assignments: list[str] = []
    params: list[Any] = []
    if "template" in fields and patch.template is not None:
        assignments.append("layout_template_id = ?")
        params.append(patch.template)
        assignments.append("spread_type = ?")
        params.append(_TEMPLATE_TO_SPREAD_TYPE.get(patch.template, "content"))
    if "chapter_title" in fields:
        assignments.append("chapter_title = ?")
        params.append(patch.chapter_title)
    if "caption" in fields:
        assignments.append("caption = ?")
        params.append(patch.caption)
        assignments.append("narrative_note = ?")
        params.append(patch.caption)

    if assignments:
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
        params.append(spread_id)
        conn.execute(f"UPDATE photo_book_spreads SET {', '.join(assignments)} WHERE id = ?", params)
        _touch_book(conn, book_id)

    return get_photo_book_detail(conn, book_id)


def delete_spread(
    conn: sqlite3.Connection,
    book_id: int,
    spread_id: int,
) -> PhotoBookDetailOut | None:
    cur = conn.execute(
        "DELETE FROM photo_book_spreads WHERE id = ? AND book_id = ?",
        (spread_id, book_id),
    )
    if cur.rowcount == 0:
        return None

    remaining = [
        int(r["id"])
        for r in conn.execute(
            "SELECT id FROM photo_book_spreads WHERE book_id = ? ORDER BY spread_index ASC, id ASC",
            (book_id,),
        ).fetchall()
    ]
    _renumber_spreads(conn, book_id, remaining)
    _touch_book(conn, book_id)
    return get_photo_book_detail(conn, book_id)


def reorder_spreads(
    conn: sqlite3.Connection,
    book_id: int,
    spread_ids: list[int],
) -> PhotoBookDetailOut | None:
    if conn.execute("SELECT 1 FROM photo_books WHERE id = ?", (book_id,)).fetchone() is None:
        return None

    existing = [
        int(r["id"])
        for r in conn.execute(
            "SELECT id FROM photo_book_spreads WHERE book_id = ? ORDER BY spread_index ASC, id ASC",
            (book_id,),
        ).fetchall()
    ]
    req_ids = [int(x) for x in dict.fromkeys(spread_ids)]
    if set(req_ids) != set(existing):
        raise ValueError("spread_ids must contain the exact set of spreads belonging to this book")

    _renumber_spreads(conn, book_id, req_ids)
    _touch_book(conn, book_id)
    return get_photo_book_detail(conn, book_id)


def upsert_slot(
    conn: sqlite3.Connection,
    book_id: int,
    spread_id: int,
    req: SlotAssignRequest,
) -> PhotoBookDetailOut | None:
    """Assign, update, or clear a photo/variant slot on a spread and refresh DPI & palette."""
    book_row = conn.execute(
        "SELECT page_width_mm, page_height_mm, bleed_mm FROM photo_books WHERE id = ?",
        (book_id,),
    ).fetchone()
    spread_row = conn.execute(
        "SELECT id, layout_template_id FROM photo_book_spreads WHERE id = ? AND book_id = ?",
        (spread_id, book_id),
    ).fetchone()
    if book_row is None or spread_row is None:
        return None

    if req.asset_id is None:
        conn.execute(
            "DELETE FROM photo_book_slots WHERE spread_id = ? AND slot_index = ?",
            (spread_id, req.slot_index),
        )
        _recompute_spread_palette(conn, spread_id)
        _touch_book(conn, book_id)
        return get_photo_book_detail(conn, book_id)

    asset_row = conn.execute(
        "SELECT id, width, height FROM assets WHERE id = ?",
        (req.asset_id,),
    ).fetchone()
    if asset_row is None:
        raise ValueError(f"Asset {req.asset_id} not found")

    src_w = asset_row["width"]
    src_h = asset_row["height"]
    if req.variant_id is not None:
        var_row = conn.execute(
            "SELECT width, height FROM asset_variants WHERE id = ? AND asset_id = ?",
            (req.variant_id, req.asset_id),
        ).fetchone()
        if var_row is None:
            raise ValueError(f"Variant {req.variant_id} does not belong to asset {req.asset_id}")
        src_w = var_row["width"]
        src_h = var_row["height"]

    template = _normalize_template(spread_row["layout_template_id"])
    boxes = get_template_slot_boxes_mm(
        template,
        float(book_row["page_width_mm"]),
        float(book_row["page_height_mm"]),
        float(book_row["bleed_mm"]),
    )
    eff_dpi_int: int | None = None
    if boxes:
        box = boxes[req.slot_index] if req.slot_index < len(boxes) else boxes[-1]
        eff_dpi = compute_effective_dpi(src_w, src_h, box[2], box[3], req.crop_json)
        eff_dpi_int = int(round(eff_dpi)) if eff_dpi is not None else None

    crop_str = json.dumps(req.crop_json, separators=(",", ":")) if req.crop_json is not None else None

    conn.execute(
        """
        INSERT INTO photo_book_slots (
            spread_id, slot_index, asset_id, variant_id, crop_rect_json,
            caption, effective_dpi
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(spread_id, slot_index) DO UPDATE SET
            asset_id = excluded.asset_id,
            variant_id = excluded.variant_id,
            crop_rect_json = excluded.crop_rect_json,
            caption = excluded.caption,
            effective_dpi = excluded.effective_dpi,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (
            spread_id,
            req.slot_index,
            req.asset_id,
            req.variant_id,
            crop_str,
            req.caption,
            eff_dpi_int,
        ),
    )
    _recompute_spread_palette(conn, spread_id)
    _touch_book(conn, book_id)
    return get_photo_book_detail(conn, book_id)


def replace_book_spreads_from_curation(
    conn: sqlite3.Connection,
    book_id: int,
    *,
    narrative_arc_summary: str | None,
    spreads_spec: list[dict[str, Any]],
    approval_id: int | None = None,
) -> PhotoBookDetailOut | None:
    """Atomically replace a photo book's spreads from an approved cloud_book_curate draft."""
    if conn.execute("SELECT 1 FROM photo_books WHERE id = ?", (book_id,)).fetchone() is None:
        return None

    conn.execute("DELETE FROM photo_book_spreads WHERE book_id = ?", (book_id,))
    conn.execute(
        """
        UPDATE photo_books
        SET narrative_arc_summary = COALESCE(?, narrative_arc_summary),
            approval_id = COALESCE(?, approval_id),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (narrative_arc_summary, approval_id, book_id),
    )

    for sp_idx, spec in enumerate(spreads_spec):
        tpl = _normalize_template(str(spec.get("template") or "1up_full_bleed"))
        chapter = spec.get("chapter_title")
        caption = spec.get("caption")
        spread_id = _insert_spread_row(
            conn,
            book_id=book_id,
            spread_index=sp_idx,
            template=tpl,
            chapter_title=str(chapter) if chapter else None,
            caption=str(caption) if caption else None,
        )
        raw_slots = spec.get("slots") or []
        for s_i, slot_spec in enumerate(raw_slots):
            if not isinstance(slot_spec, dict):
                continue
            aid = slot_spec.get("asset_id")
            if aid is None:
                continue
            if conn.execute("SELECT 1 FROM assets WHERE id = ?", (int(aid),)).fetchone() is None:
                continue
            slot_idx = int(slot_spec.get("slot_index", s_i))
            slot_caption = slot_spec.get("caption")
            upsert_slot(
                conn,
                book_id,
                spread_id,
                SlotAssignRequest(
                    slot_index=slot_idx,
                    asset_id=int(aid),
                    caption=str(slot_caption) if slot_caption else None,
                ),
            )
            conn.execute(
                "UPDATE photo_book_slots SET caption_source = 'gemini_curator' WHERE spread_id = ? AND slot_index = ?",
                (spread_id, slot_idx),
            )

    return get_photo_book_detail(conn, book_id)
