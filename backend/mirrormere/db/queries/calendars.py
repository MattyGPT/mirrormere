"""Printable Photo Calendar CRUD, holiday & liturgical engine, and family milestone formatting."""

from __future__ import annotations

import calendar as py_calendar
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from mirrormere.db.queries.books import compute_effective_dpi

CalendarFormatPreset = Literal[
    "wall_11x17",
    "wall_12x12",
    "wall_8.5x11",
    "wall_a4",
    "desk_8x6",
]
CalendarVendorProfile = Literal["blurb", "saal", "whitewall", "generic"]
CalendarTheme = Literal["editorial_paper", "classic_minimal", "dark_gallery"]
CalendarWeekStart = Literal["sunday", "monday"]

DEFAULT_MIN_PRINT_DPI = 240


@dataclass(frozen=True, slots=True)
class CalendarFormatSpec:
    preset: CalendarFormatPreset
    label: str
    width_mm: float
    height_mm: float
    photo_height_ratio: float
    preferred_orientation: Literal["landscape", "square", "portrait"]


@dataclass(frozen=True, slots=True)
class CalendarVendorSpec:
    profile: CalendarVendorProfile
    label: str
    bleed_mm: float
    safe_margin_mm: float
    strip_icc: bool


CALENDAR_FORMAT_SPECS: dict[CalendarFormatPreset, CalendarFormatSpec] = {
    "wall_11x17": CalendarFormatSpec(
        preset="wall_11x17",
        label='11×17" Folded Wall Calendar',
        width_mm=279.4,
        height_mm=431.8,
        photo_height_ratio=0.50,
        preferred_orientation="landscape",
    ),
    "wall_12x12": CalendarFormatSpec(
        preset="wall_12x12",
        label='12×12" Square Wall Calendar',
        width_mm=304.8,
        height_mm=304.8,
        photo_height_ratio=0.56,
        preferred_orientation="square",
    ),
    "wall_8.5x11": CalendarFormatSpec(
        preset="wall_8.5x11",
        label='8.5×11" US Letter Wall Calendar',
        width_mm=215.9,
        height_mm=279.4,
        photo_height_ratio=0.55,
        preferred_orientation="landscape",
    ),
    "wall_a4": CalendarFormatSpec(
        preset="wall_a4",
        label="A4 Wall Calendar",
        width_mm=210.0,
        height_mm=297.0,
        photo_height_ratio=0.55,
        preferred_orientation="landscape",
    ),
    "desk_8x6": CalendarFormatSpec(
        preset="desk_8x6",
        label='8×6" Desk Easel Calendar',
        width_mm=203.2,
        height_mm=152.4,
        photo_height_ratio=0.52,
        preferred_orientation="landscape",
    ),
}

CALENDAR_VENDOR_SPECS: dict[CalendarVendorProfile, CalendarVendorSpec] = {
    "blurb": CalendarVendorSpec(
        profile="blurb",
        label="Blurb",
        bleed_mm=3.175,
        safe_margin_mm=6.35,
        strip_icc=False,
    ),
    "saal": CalendarVendorSpec(
        profile="saal",
        label="Saal Digital",
        bleed_mm=3.0,
        safe_margin_mm=5.0,
        strip_icc=True,
    ),
    "whitewall": CalendarVendorSpec(
        profile="whitewall",
        label="WhiteWall",
        bleed_mm=3.0,
        safe_margin_mm=5.0,
        strip_icc=False,
    ),
    "generic": CalendarVendorSpec(
        profile="generic",
        label="Generic Print Lab",
        bleed_mm=3.0,
        safe_margin_mm=4.0,
        strip_icc=False,
    ),
}

VALID_THEMES: frozenset[str] = frozenset({"editorial_paper", "classic_minimal", "dark_gallery"})
VALID_WEEK_STARTS: frozenset[str] = frozenset({"sunday", "monday"})
VALID_BASE_COUNTRIES: frozenset[str] = frozenset({"US", "UK", "CA", "none"})

_ORDINAL_KEYWORD_RE = re.compile(r"\b(birthday|bday|anniversary)\b", re.IGNORECASE)
_EXISTING_ORDINAL_RE = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)


# ============================================================================
# Pydantic DTOs (Calendar Studio API Contract)
# ============================================================================


class CalendarHolidayOut(BaseModel):
    date: str
    name: str
    kind: Literal["civic", "liturgical"]
    is_holy_day: bool = False


class CalendarHolidayPreviewResponse(BaseModel):
    year: int
    holidays: list[CalendarHolidayOut] = Field(default_factory=list)


class CalendarCustomEvent(BaseModel):
    id: str | None = None
    month: int = Field(ge=1, le=12)
    day: int = Field(ge=1, le=31)
    label: str = Field(min_length=1, max_length=160)
    kind: str = Field(default="birthday", max_length=40)
    origin_year: int | None = Field(default=None, ge=1800, le=2200)
    color: str | None = Field(default=None, max_length=32)
    formatted_label: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_start_year_alias(cls, data: Any) -> Any:
        if isinstance(data, dict):
            copied = dict(data)
            if copied.get("origin_year") is None and copied.get("start_year") is not None:
                copied["origin_year"] = copied.get("start_year")
            if copied.get("origin_year") == "":
                copied["origin_year"] = None
            return copied
        return data


class CalendarMonthSlot(BaseModel):
    month: int = Field(ge=1, le=12)
    year: int = Field(ge=1970, le=2150)
    asset_id: int | None = None
    title: str | None = Field(default=None, max_length=200)
    caption: str | None = Field(default=None, max_length=600)
    crop_x: float = Field(default=0.5, ge=0.0, le=1.0)
    crop_y: float = Field(default=0.5, ge=0.0, le=1.0)
    zoom: float = Field(default=1.0, ge=1.0, le=4.0)
    rationale: str | None = None
    runner_ups: list[dict[str, Any]] = Field(default_factory=list)
    micro_url: str | None = None
    grid_url: str | None = None
    loupe_url: str | None = None
    filename: str | None = None
    source_width: int | None = None
    source_height: int | None = None
    effective_dpi: float | None = None
    dpi_warning: bool = False


class CalendarProjectOut(BaseModel):
    id: int
    title: str
    year: int
    start_month: int = 1
    format_preset: CalendarFormatPreset = "wall_11x17"
    vendor_profile: CalendarVendorProfile = "blurb"
    theme: CalendarTheme = "editorial_paper"
    week_start: CalendarWeekStart = "sunday"
    holidays_country: str = "US"
    include_liturgical: bool = False
    custom_events: list[CalendarCustomEvent] = Field(default_factory=list)
    cover_asset_id: int | None = None
    cover_title: str | None = None
    cover_caption: str | None = None
    cover_crop_x: float = 0.5
    cover_crop_y: float = 0.5
    cover_zoom: float = 1.0
    cover_rationale: str | None = None
    cover_runner_ups: list[dict[str, Any]] = Field(default_factory=list)
    cover_url: str | None = None
    cover_loupe_url: str | None = None
    months: list[CalendarMonthSlot] = Field(default_factory=list)
    page_width_mm: float = 279.4
    page_height_mm: float = 431.8
    bleed_mm: float = 3.175
    dpi_warning_count: int = 0
    created_at: str
    updated_at: str


class CalendarProjectListResponse(BaseModel):
    items: list[CalendarProjectOut] = Field(default_factory=list)


class CalendarCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    year: int = Field(default=2027, ge=1970, le=2150)
    start_month: int = Field(default=1, ge=1, le=12)
    format_preset: str = "wall_11x17"
    vendor_profile: str = "blurb"
    theme: str = "editorial_paper"
    week_start: CalendarWeekStart = "sunday"
    holidays_country: str = "US"
    include_liturgical: bool = False
    custom_events: list[CalendarCustomEvent] = Field(default_factory=list)
    cover_asset_id: int | None = None
    cover_title: str | None = Field(default=None, max_length=200)
    cover_caption: str | None = Field(default=None, max_length=600)
    cover_crop_x: float = Field(default=0.5, ge=0.0, le=1.0)
    cover_crop_y: float = Field(default=0.5, ge=0.0, le=1.0)
    cover_zoom: float = Field(default=1.0, ge=1.0, le=4.0)
    months: list[dict[str, Any]] | None = None
    asset_ids: list[int] | None = None


class CalendarUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    year: int | None = Field(default=None, ge=1970, le=2150)
    start_month: int | None = Field(default=None, ge=1, le=12)
    format_preset: str | None = None
    vendor_profile: str | None = None
    theme: str | None = None
    week_start: CalendarWeekStart | None = None
    holidays_country: str | None = None
    include_liturgical: bool | None = None
    custom_events: list[CalendarCustomEvent] | None = None
    cover_asset_id: int | None = None
    cover_title: str | None = Field(default=None, max_length=200)
    cover_caption: str | None = Field(default=None, max_length=600)
    cover_crop_x: float | None = Field(default=None, ge=0.0, le=1.0)
    cover_crop_y: float | None = Field(default=None, ge=0.0, le=1.0)
    cover_zoom: float | None = Field(default=None, ge=1.0, le=4.0)
    months: list[dict[str, Any]] | None = None


class CalendarExportRequest(BaseModel):
    format: Literal["pdf", "jpeg_zip"] = "pdf"
    dpi: int = Field(default=300, ge=72, le=600)


class CalendarExportResult(BaseModel):
    calendar_id: int
    format: Literal["pdf", "jpeg_zip"]
    filename: str
    output_path: str
    download_url: str
    page_count: int
    byte_size: int


class CalendarFromShareRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    year: int | None = Field(default=None, ge=1970, le=2150)
    start_month: int = Field(default=1, ge=1, le=12)


# ============================================================================
# Format, Vendor & Country Normalization Helpers
# ============================================================================


def normalize_format_preset(raw: str | None) -> CalendarFormatPreset:
    cleaned = (raw or "wall_11x17").strip().lower()
    if cleaned in CALENDAR_FORMAT_SPECS:
        return cleaned  # type: ignore[return-value]
    raise ValueError(
        f"Unsupported calendar format_preset {raw!r}; expected one of {sorted(CALENDAR_FORMAT_SPECS)}"
    )


def normalize_vendor_profile(raw: str | None) -> CalendarVendorProfile:
    cleaned = (raw or "blurb").strip().lower()
    aliases = {"saal_digital": "saal", "standard": "generic"}
    mapped = aliases.get(cleaned, cleaned)
    if mapped in CALENDAR_VENDOR_SPECS:
        return mapped  # type: ignore[return-value]
    raise ValueError(
        f"Unsupported calendar vendor_profile {raw!r}; expected one of {sorted(CALENDAR_VENDOR_SPECS)}"
    )


def normalize_theme(raw: str | None) -> CalendarTheme:
    cleaned = (raw or "editorial_paper").strip().lower()
    if cleaned in VALID_THEMES:
        return cleaned  # type: ignore[return-value]
    raise ValueError(f"Unsupported calendar theme {raw!r}; expected one of {sorted(VALID_THEMES)}")


def parse_holidays_country_storage(raw: str | None) -> tuple[str, bool]:
    """Split stored holidays_country (e.g. 'US+Catholic') into (base_country, include_liturgical)."""
    text = (raw or "US").strip()
    if not text:
        return "none", False
    parts = [p.strip() for p in text.split("+") if p.strip()]
    include_liturgical = False
    base = "none"
    for part in parts:
        lower = part.lower()
        if lower in ("catholic", "liturgical", "christian"):
            include_liturgical = True
        elif lower == "none":
            base = "none"
        elif part.upper() in ("US", "UK", "CA"):
            base = part.upper()
        else:
            base = part.upper()
    return base, include_liturgical


def encode_holidays_country_storage(
    holidays_country: str | None,
    include_liturgical: bool = False,
) -> str:
    """Encode base country + include_liturgical into the single `holidays_country` SQLite column."""
    parsed_base, parsed_lit = parse_holidays_country_storage(holidays_country)
    if parsed_base not in VALID_BASE_COUNTRIES:
        raise ValueError(
            f"Unsupported holidays_country {holidays_country!r}; expected one of US, UK, CA, none (optionally with +Catholic)"
        )
    lit = bool(include_liturgical or parsed_lit)
    if lit:
        return f"{parsed_base}+Catholic"
    return parsed_base


def iter_calendar_months(year: int, start_month: int = 1) -> list[tuple[int, int]]:
    """Return 12 consecutive (year, month) tuples starting from (year, start_month)."""
    out: list[tuple[int, int]] = []
    cur_y = int(year)
    cur_m = int(start_month)
    for _ in range(12):
        out.append((cur_y, cur_m))
        cur_m += 1
        if cur_m > 12:
            cur_m = 1
            cur_y += 1
    return out


# ============================================================================
# Holiday, Liturgical & Family Milestone Engine
# ============================================================================


def compute_gregorian_easter(year: int) -> date:
    """Compute Gregorian Easter Sunday using the Anonymous Gregorian (Meeus/Jones/Butcher) algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday_of_month(year: int, month: int, weekday: int, nth: int) -> date:
    """Return the nth occurrence (1-indexed) of weekday (Mon=0..Sun=6) in (year, month)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (nth - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday (Mon=0..Sun=6) in (year, month)."""
    last_day = py_calendar.monthrange(year, month)[1]
    last = date(year, month, last_day)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _us_civic_holidays(year: int) -> list[CalendarHolidayOut]:
    entries: list[tuple[date, str]] = [
        (date(year, 1, 1), "New Year's Day"),
        (_nth_weekday_of_month(year, 1, 0, 3), "Martin Luther King Jr. Day"),
        (date(year, 2, 14), "Valentine's Day"),
        (_nth_weekday_of_month(year, 2, 0, 3), "Presidents' Day"),
        (date(year, 3, 17), "St. Patrick's Day"),
        (_nth_weekday_of_month(year, 5, 6, 2), "Mother's Day"),
        (_last_weekday_of_month(year, 5, 0), "Memorial Day"),
        (_nth_weekday_of_month(year, 6, 6, 3), "Father's Day"),
        (date(year, 6, 19), "Juneteenth"),
        (date(year, 7, 4), "Independence Day"),
        (_nth_weekday_of_month(year, 9, 0, 1), "Labor Day"),
        (date(year, 10, 31), "Halloween"),
        (date(year, 11, 11), "Veterans Day"),
        (_nth_weekday_of_month(year, 11, 3, 4), "Thanksgiving"),
        (date(year, 12, 25), "Christmas Day"),
    ]
    return [
        CalendarHolidayOut(date=dt.isoformat(), name=name, kind="civic", is_holy_day=False)
        for dt, name in entries
    ]


def _uk_civic_holidays(year: int) -> list[CalendarHolidayOut]:
    easter = compute_gregorian_easter(year)
    entries: list[tuple[date, str]] = [
        (date(year, 1, 1), "New Year's Day"),
        (easter - timedelta(days=2), "Good Friday"),
        (easter + timedelta(days=1), "Easter Monday"),
        (_nth_weekday_of_month(year, 5, 0, 1), "Early May Bank Holiday"),
        (_last_weekday_of_month(year, 5, 0), "Spring Bank Holiday"),
        (_last_weekday_of_month(year, 8, 0), "Summer Bank Holiday"),
        (date(year, 12, 25), "Christmas Day"),
        (date(year, 12, 26), "Boxing Day"),
    ]
    return [
        CalendarHolidayOut(date=dt.isoformat(), name=name, kind="civic", is_holy_day=False)
        for dt, name in entries
    ]


def _ca_civic_holidays(year: int) -> list[CalendarHolidayOut]:
    easter = compute_gregorian_easter(year)
    # Victoria Day: Monday immediately preceding May 25
    may24 = date(year, 5, 24)
    victoria_day = may24 - timedelta(days=may24.weekday())
    entries: list[tuple[date, str]] = [
        (date(year, 1, 1), "New Year's Day"),
        (_nth_weekday_of_month(year, 2, 0, 3), "Family Day"),
        (easter - timedelta(days=2), "Good Friday"),
        (victoria_day, "Victoria Day"),
        (date(year, 7, 1), "Canada Day"),
        (_nth_weekday_of_month(year, 8, 0, 1), "Civic Holiday"),
        (_nth_weekday_of_month(year, 9, 0, 1), "Labour Day"),
        (date(year, 9, 30), "National Day for Truth and Reconciliation"),
        (_nth_weekday_of_month(year, 10, 0, 2), "Thanksgiving"),
        (date(year, 11, 11), "Remembrance Day"),
        (date(year, 12, 25), "Christmas Day"),
        (date(year, 12, 26), "Boxing Day"),
    ]
    return [
        CalendarHolidayOut(date=dt.isoformat(), name=name, kind="civic", is_holy_day=False)
        for dt, name in entries
    ]


def _catholic_liturgical_holidays(year: int) -> list[CalendarHolidayOut]:
    easter = compute_gregorian_easter(year)
    dec25 = date(year, 12, 25)
    # 4th Sunday of Advent is the Sunday strictly before Dec 25 (Dec 18..24)
    days_back_to_4th_advent = (dec25.weekday() + 1) % 7 or 7
    first_advent = dec25 - timedelta(days=days_back_to_4th_advent + 21)
    # Feast of the Holy Family: Sunday within Dec 26..31, or Dec 30 when Christmas is Sunday
    if dec25.weekday() == 6:
        holy_family = date(year, 12, 30)
    else:
        holy_family = dec25 + timedelta(days=6 - dec25.weekday())

    entries: list[tuple[date, str, bool]] = [
        (date(year, 1, 1), "Solemnity of Mary, Mother of God", True),
        (date(year, 1, 6), "Epiphany", False),
        (easter - timedelta(days=46), "Ash Wednesday", False),
        (date(year, 3, 19), "Solemnity of St. Joseph", False),
        (date(year, 3, 25), "Annunciation of the Lord", False),
        (easter - timedelta(days=7), "Palm Sunday", False),
        (easter - timedelta(days=2), "Good Friday", False),
        (easter, "Easter Sunday", True),
        (easter + timedelta(days=39), "Ascension Thursday", True),
        (easter + timedelta(days=49), "Pentecost Sunday", False),
        (easter + timedelta(days=60), "Corpus Christi", False),
        (date(year, 8, 15), "Assumption of Mary", True),
        (date(year, 11, 1), "All Saints' Day", True),
        (first_advent, "First Sunday of Advent", False),
        (date(year, 12, 8), "Immaculate Conception", True),
        (dec25, "Christmas (Nativity of the Lord)", True),
        (holy_family, "Feast of the Holy Family", False),
    ]
    return [
        CalendarHolidayOut(date=dt.isoformat(), name=name, kind="liturgical", is_holy_day=is_holy)
        for dt, name, is_holy in entries
    ]


def get_holidays_for_year(
    year: int,
    *,
    holidays_country: str = "US",
    include_liturgical: bool = False,
) -> list[CalendarHolidayOut]:
    """Compute civic and optional Catholic liturgical holidays for the given year."""
    base_country, embedded_lit = parse_holidays_country_storage(holidays_country)
    want_liturgical = bool(include_liturgical or embedded_lit)

    items: list[CalendarHolidayOut] = []
    if base_country == "US":
        items.extend(_us_civic_holidays(year))
    elif base_country == "UK":
        items.extend(_uk_civic_holidays(year))
    elif base_country == "CA":
        items.extend(_ca_civic_holidays(year))
    elif base_country != "none":
        raise ValueError(f"Unsupported holidays_country: {holidays_country!r}")

    if want_liturgical:
        items.extend(_catholic_liturgical_holidays(year))

    items.sort(key=lambda h: (h.date, 0 if h.kind == "civic" else 1, h.name))
    return items


def ordinal_suffix(n: int) -> str:
    """Return English ordinal string (1 -> '1st', 2 -> '2nd', 12 -> '12th', 21 -> '21st')."""
    abs_n = abs(int(n))
    suffix = "th" if 11 <= (abs_n % 100) <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(abs_n % 10, "th")
    return f"{n}{suffix}"


def format_custom_event_label(
    label: str,
    *,
    event_year: int,
    origin_year: int | None = None,
    kind: str | None = None,
) -> str:
    """Auto-format turning ages & anniversary ordinals (e.g. 'Evie's Birthday' + 2015 -> 'Evie's 12th Birthday')."""
    clean = label.strip()
    if not clean or origin_year is None:
        return clean
    delta = int(event_year) - int(origin_year)
    if delta <= 0:
        return clean
    ord_str = ordinal_suffix(delta)
    if _EXISTING_ORDINAL_RE.search(clean) or re.search(rf"\b{delta}\b", clean):
        return clean

    match = _ORDINAL_KEYWORD_RE.search(clean)
    if match:
        prefix = clean[: match.start()]
        suffix_part = clean[match.start() :]
        if prefix.strip().lower() in ("wedding",):
            return f"{ord_str} {clean}"
        return f"{prefix}{ord_str} {suffix_part}"

    if (kind or "").strip().lower() == "anniversary":
        return f"{clean} ({ord_str} Anniversary)"
    return f"{clean} ({ord_str})"


def get_month_events_map(
    year: int,
    month: int,
    *,
    holidays_country: str = "US",
    include_liturgical: bool = False,
    custom_events: list[CalendarCustomEvent] | list[dict[str, Any]] = (),
) -> dict[int, list[dict[str, Any]]]:
    """Return day -> ordered list of holiday/liturgical/family event dicts for a specific (year, month)."""
    by_day: dict[int, list[dict[str, Any]]] = {}
    prefix = f"{year:04d}-{month:02d}-"

    holidays = get_holidays_for_year(
        year,
        holidays_country=holidays_country,
        include_liturgical=include_liturgical,
    )
    for h in holidays:
        if not h.date.startswith(prefix):
            continue
        day_num = int(h.date[8:10])
        day_list = by_day.setdefault(day_num, [])
        # Avoid duplicate Christmas Day / Christmas clutter on same printed cell when both enabled
        if (
            h.kind == "liturgical"
            and day_num == 25
            and month == 12
            and any(e["kind"] == "civic" and "christmas" in e["label"].lower() for e in day_list)
        ):
            for e in day_list:
                if e["kind"] == "civic" and "christmas" in e["label"].lower():
                    e["is_holy_day"] = True
            continue
        day_list.append(
            {
                "label": h.name,
                "kind": h.kind,
                "is_holy_day": h.is_holy_day,
                "color": None,
            }
        )

    max_day = py_calendar.monthrange(year, month)[1]
    for raw_ev in custom_events:
        if isinstance(raw_ev, CalendarCustomEvent):
            ev_month = raw_ev.month
            ev_day = raw_ev.day
            ev_label = raw_ev.label
            ev_origin = raw_ev.origin_year
            ev_kind = raw_ev.kind
            ev_color = raw_ev.color
        elif isinstance(raw_ev, dict):
            try:
                ev_month = int(raw_ev["month"])
                ev_day = int(raw_ev["day"])
                ev_label = str(raw_ev["label"])
            except (KeyError, TypeError, ValueError):
                continue
            raw_orig = raw_ev.get("origin_year")
            if raw_orig is None:
                raw_orig = raw_ev.get("start_year")
            ev_origin = int(raw_orig) if raw_orig is not None and str(raw_orig).strip() else None
            ev_kind = str(raw_ev.get("kind") or "family")
            ev_color = str(raw_ev["color"]) if raw_ev.get("color") else None
        else:
            continue

        if ev_month != month:
            continue
        clamped_day = min(max(1, ev_day), max_day)
        formatted = format_custom_event_label(
            ev_label,
            event_year=year,
            origin_year=ev_origin,
            kind=ev_kind,
        )
        by_day.setdefault(clamped_day, []).append(
            {
                "label": formatted,
                "kind": "custom",
                "is_holy_day": False,
                "color": ev_color,
            }
        )

    return by_day


# ============================================================================
# SQLite CRUD & Hydration
# ============================================================================


def _default_months_payload(
    year: int,
    start_month: int,
    *,
    seed_asset_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    pairs = iter_calendar_months(year, start_month)
    out: list[dict[str, Any]] = []
    for idx, (yr, mo) in enumerate(pairs):
        aid = seed_asset_ids[idx] if (seed_asset_ids and idx < len(seed_asset_ids)) else None
        out.append(
            {
                "month": mo,
                "year": yr,
                "asset_id": aid,
                "title": None,
                "caption": None,
                "crop_x": 0.5,
                "crop_y": 0.5,
                "zoom": 1.0,
                "rationale": None,
                "runner_ups": [],
            }
        )
    return out


def _normalize_custom_events_for_storage(
    events: list[CalendarCustomEvent],
) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for ev in events:
        cleaned.append(
            {
                "id": (ev.id or "").strip() or uuid.uuid4().hex[:10],
                "month": int(ev.month),
                "day": int(ev.day),
                "label": ev.label.strip(),
                "kind": (ev.kind or "birthday").strip()[:40],
                "origin_year": int(ev.origin_year) if ev.origin_year is not None else None,
                "color": ev.color.strip() if ev.color and ev.color.strip() else None,
            }
        )
    return cleaned


def _validate_asset_ids_exist(conn: sqlite3.Connection, asset_ids: list[int]) -> set[int]:
    unique = list(dict.fromkeys(int(a) for a in asset_ids if a is not None))
    if not unique:
        return set()
    ph = ",".join("?" for _ in unique)
    rows = conn.execute(
        f"SELECT id FROM assets WHERE id IN ({ph}) AND status = 'active'",
        unique,
    ).fetchall()
    return {int(r["id"]) for r in rows}


def _merge_months_payload(
    conn: sqlite3.Connection,
    *,
    year: int,
    start_month: int,
    existing_raw: list[dict[str, Any]],
    incoming_raw: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Normalize a 12-month array aligned to (year, start_month), validating referenced asset IDs."""
    target_pairs = iter_calendar_months(year, start_month)
    existing_by_month = {
        int(m.get("month", 0)): m
        for m in existing_raw
        if isinstance(m, dict) and 1 <= int(m.get("month", 0)) <= 12
    }

    source_by_month: dict[int, dict[str, Any]] = dict(existing_by_month)
    if incoming_raw is not None:
        if len(incoming_raw) == 12:
            # Full replacement / update of all 12 months
            source_by_month = {}
        for idx, item in enumerate(incoming_raw):
            if not isinstance(item, dict):
                continue
            raw_m = item.get("month")
            if raw_m is not None:
                m_num = int(raw_m)
            elif idx < len(target_pairs):
                m_num = target_pairs[idx][1]
            else:
                continue
            if not (1 <= m_num <= 12):
                continue
            prev = existing_by_month.get(m_num, {})
            merged = dict(prev)
            for key in (
                "asset_id",
                "title",
                "caption",
                "crop_x",
                "crop_y",
                "zoom",
                "rationale",
                "runner_ups",
            ):
                if key in item:
                    merged[key] = item[key]
            source_by_month[m_num] = merged

    referenced_ids: list[int] = []
    for entry in source_by_month.values():
        aid = entry.get("asset_id")
        if aid is not None:
            referenced_ids.append(int(aid))
    valid_ids = _validate_asset_ids_exist(conn, referenced_ids)

    normalized: list[dict[str, Any]] = []
    for yr, mo in target_pairs:
        src = source_by_month.get(mo, {})
        raw_aid = src.get("asset_id")
        aid: int | None = None
        if raw_aid is not None:
            cand = int(raw_aid)
            if cand not in valid_ids:
                raise ValueError(f"Asset {cand} not found")
            aid = cand

        crop_x = max(0.0, min(1.0, float(src.get("crop_x", 0.5))))
        crop_y = max(0.0, min(1.0, float(src.get("crop_y", 0.5))))
        zoom = max(1.0, min(4.0, float(src.get("zoom", 1.0))))
        raw_title = src.get("title")
        raw_caption = src.get("caption")
        raw_rationale = src.get("rationale")
        raw_runners = src.get("runner_ups")
        clean_runners: list[dict[str, Any]] = []
        if isinstance(raw_runners, list):
            for ru in raw_runners[:4]:
                if isinstance(ru, dict) and ru.get("asset_id") is not None:
                    clean_runners.append(
                        {
                            "asset_id": int(ru["asset_id"]),
                            "score": round(float(ru.get("score", 0.0)), 4),
                            "rationale": str(ru.get("rationale") or "")[:300],
                        }
                    )

        normalized.append(
            {
                "month": mo,
                "year": yr,
                "asset_id": aid,
                "title": str(raw_title).strip()[:200] if raw_title and str(raw_title).strip() else None,
                "caption": (
                    str(raw_caption).strip()[:600] if raw_caption and str(raw_caption).strip() else None
                ),
                "crop_x": round(crop_x, 4),
                "crop_y": round(crop_y, 4),
                "zoom": round(zoom, 4),
                "rationale": (
                    str(raw_rationale).strip()[:400]
                    if raw_rationale and str(raw_rationale).strip()
                    else None
                ),
                "runner_ups": clean_runners,
            }
        )
    return normalized


def _unpack_months_json(raw: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse months_json supporting both plain list `[...]` and envelope `{"months": [...], "cover": {...}}`."""
    try:
        parsed = json.loads(str(raw or "[]"))
    except json.JSONDecodeError:
        return [], {}
    if isinstance(parsed, list):
        return [m for m in parsed if isinstance(m, dict)], {}
    if isinstance(parsed, dict):
        months = parsed.get("months")
        cover = parsed.get("cover")
        return (
            [m for m in months if isinstance(m, dict)] if isinstance(months, list) else [],
            dict(cover) if isinstance(cover, dict) else {},
        )
    return [], {}


def _pack_months_json(months: list[dict[str, Any]], cover_meta: dict[str, Any] | None = None) -> str:
    clean_cover: dict[str, Any] = {}
    if isinstance(cover_meta, dict):
        for k in ("title", "caption", "rationale"):
            v = cover_meta.get(k)
            if v is not None and str(v).strip():
                clean_cover[k] = str(v).strip()[:600]
        if cover_meta.get("crop_x") is not None:
            clean_cover["crop_x"] = round(max(0.0, min(1.0, float(cover_meta["crop_x"]))), 4)
        if cover_meta.get("crop_y") is not None:
            clean_cover["crop_y"] = round(max(0.0, min(1.0, float(cover_meta["crop_y"]))), 4)
        if cover_meta.get("zoom") is not None:
            clean_cover["zoom"] = round(max(1.0, min(4.0, float(cover_meta["zoom"]))), 4)
        raw_ru = cover_meta.get("runner_ups")
        if isinstance(raw_ru, list) and raw_ru:
            clean_cover["runner_ups"] = [
                {
                    "asset_id": int(r["asset_id"]),
                    "score": round(float(r.get("score", 0.0)), 4),
                    "rationale": str(r.get("rationale") or "")[:300],
                }
                for r in raw_ru[:4]
                if isinstance(r, dict) and r.get("asset_id") is not None
            ]
    if clean_cover:
        return json.dumps({"months": months, "cover": clean_cover}, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(months, ensure_ascii=False, separators=(",", ":"))


def _hydrate_calendar_row(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
) -> CalendarProjectOut:
    cal_id = int(row["id"])
    year = int(row["year"])
    start_month = int(row["start_month"])
    try:
        fmt = normalize_format_preset(str(row["format_preset"]))
    except ValueError:
        fmt = "wall_11x17"
    try:
        vendor = normalize_vendor_profile(str(row["vendor_profile"]))
    except ValueError:
        vendor = "blurb"
    try:
        theme = normalize_theme(str(row["theme"]))
    except ValueError:
        theme = "editorial_paper"

    week_start: CalendarWeekStart = (
        "monday" if str(row["week_start"]).lower() == "monday" else "sunday"
    )
    base_country, include_liturgical = parse_holidays_country_storage(str(row["holidays_country"]))

    fmt_spec = CALENDAR_FORMAT_SPECS[fmt]
    vendor_spec = CALENDAR_VENDOR_SPECS[vendor]
    photo_box_w_mm = fmt_spec.width_mm + 2.0 * vendor_spec.bleed_mm
    photo_box_h_mm = fmt_spec.height_mm * fmt_spec.photo_height_ratio + vendor_spec.bleed_mm

    raw_months, cover_meta = _unpack_months_json(row["months_json"])

    raw_by_month = {
        int(m["month"]): m
        for m in raw_months
        if isinstance(m, dict) and m.get("month") is not None
    }

    cover_asset_id = int(row["cover_asset_id"]) if row["cover_asset_id"] is not None else None
    all_asset_ids: set[int] = set()
    if cover_asset_id is not None:
        all_asset_ids.add(cover_asset_id)
    for m_item in raw_by_month.values():
        if m_item.get("asset_id") is not None:
            all_asset_ids.add(int(m_item["asset_id"]))

    asset_meta: dict[int, sqlite3.Row] = {}
    if all_asset_ids:
        ph = ",".join("?" for _ in all_asset_ids)
        arows = conn.execute(
            f"SELECT id, filename, width, height FROM assets WHERE id IN ({ph})",
            list(all_asset_ids),
        ).fetchall()
        asset_meta = {int(ar["id"]): ar for ar in arows}

    months_out: list[CalendarMonthSlot] = []
    dpi_warning_count = 0
    month_year_lookup: dict[int, int] = {}
    for yr, mo in iter_calendar_months(year, start_month):
        month_year_lookup[mo] = yr
        src = raw_by_month.get(mo, {})
        raw_aid = src.get("asset_id")
        aid = int(raw_aid) if raw_aid is not None else None
        zoom = max(1.0, min(4.0, float(src.get("zoom", 1.0))))
        crop_x = max(0.0, min(1.0, float(src.get("crop_x", 0.5))))
        crop_y = max(0.0, min(1.0, float(src.get("crop_y", 0.5))))

        meta = asset_meta.get(aid) if aid is not None else None
        src_w = int(meta["width"]) if (meta is not None and meta["width"]) else None
        src_h = int(meta["height"]) if (meta is not None and meta["height"]) else None
        eff_dpi: float | None = None
        if src_w and src_h:
            zoom_crop = {"w": 1.0 / zoom, "h": 1.0 / zoom}
            eff_dpi = compute_effective_dpi(
                src_w, src_h, photo_box_w_mm, photo_box_h_mm, zoom_crop
            )
        dpi_warn = eff_dpi is not None and eff_dpi < float(DEFAULT_MIN_PRINT_DPI)
        if dpi_warn:
            dpi_warning_count += 1

        months_out.append(
            CalendarMonthSlot(
                month=mo,
                year=yr,
                asset_id=aid,
                title=src.get("title"),
                caption=src.get("caption"),
                crop_x=crop_x,
                crop_y=crop_y,
                zoom=zoom,
                rationale=src.get("rationale"),
                runner_ups=list(src.get("runner_ups") or []),
                micro_url=f"/media/proxy/{aid}/micro_320" if aid is not None else None,
                grid_url=f"/media/proxy/{aid}/grid_640" if aid is not None else None,
                loupe_url=f"/media/proxy/{aid}/loupe_2560" if aid is not None else None,
                filename=str(meta["filename"]) if meta is not None else None,
                source_width=src_w,
                source_height=src_h,
                effective_dpi=eff_dpi,
                dpi_warning=dpi_warn,
            )
        )

    raw_events: list[dict[str, Any]] = []
    try:
        parsed_ev = json.loads(str(row["custom_events_json"] or "[]"))
        if isinstance(parsed_ev, list):
            raw_events = parsed_ev
    except json.JSONDecodeError:
        raw_events = []

    custom_events_out: list[CalendarCustomEvent] = []
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        try:
            ev_month = int(ev["month"])
            ev_day = int(ev["day"])
            ev_label = str(ev["label"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not ev_label or not (1 <= ev_month <= 12) or not (1 <= ev_day <= 31):
            continue
        raw_orig = ev.get("origin_year")
        ev_orig = int(raw_orig) if raw_orig is not None else None
        ev_kind = str(ev.get("kind") or "birthday")
        ev_year = month_year_lookup.get(ev_month, year)
        formatted = format_custom_event_label(
            ev_label,
            event_year=ev_year,
            origin_year=ev_orig,
            kind=ev_kind,
        )
        custom_events_out.append(
            CalendarCustomEvent(
                id=str(ev.get("id") or uuid.uuid4().hex[:10]),
                month=ev_month,
                day=ev_day,
                label=ev_label,
                kind=ev_kind,
                origin_year=ev_orig,
                color=str(ev["color"]) if ev.get("color") else None,
                formatted_label=formatted,
            )
        )

    fallback_cover_id = cover_asset_id
    if fallback_cover_id is None:
        fallback_cover_id = next((m.asset_id for m in months_out if m.asset_id is not None), None)

    return CalendarProjectOut(
        id=cal_id,
        title=str(row["title"]),
        year=year,
        start_month=start_month,
        format_preset=fmt,
        vendor_profile=vendor,
        theme=theme,
        week_start=week_start,
        holidays_country=base_country,
        include_liturgical=include_liturgical,
        custom_events=custom_events_out,
        cover_asset_id=cover_asset_id,
        cover_title=cover_meta.get("title"),
        cover_caption=cover_meta.get("caption"),
        cover_crop_x=float(cover_meta.get("crop_x", 0.5)),
        cover_crop_y=float(cover_meta.get("crop_y", 0.5)),
        cover_zoom=float(cover_meta.get("zoom", 1.0)),
        cover_rationale=cover_meta.get("rationale"),
        cover_runner_ups=list(cover_meta.get("runner_ups") or []),
        cover_url=f"/media/proxy/{fallback_cover_id}/grid_640" if fallback_cover_id else None,
        cover_loupe_url=f"/media/proxy/{fallback_cover_id}/loupe_2560" if fallback_cover_id else None,
        months=months_out,
        page_width_mm=fmt_spec.width_mm,
        page_height_mm=fmt_spec.height_mm,
        bleed_mm=vendor_spec.bleed_mm,
        dpi_warning_count=dpi_warning_count,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def list_calendars(conn: sqlite3.Connection) -> list[CalendarProjectOut]:
    rows = conn.execute(
        "SELECT * FROM calendar_projects ORDER BY updated_at DESC, id DESC"
    ).fetchall()
    return [_hydrate_calendar_row(conn, r) for r in rows]


def get_calendar(conn: sqlite3.Connection, calendar_id: int) -> CalendarProjectOut | None:
    row = conn.execute(
        "SELECT * FROM calendar_projects WHERE id = ?",
        (int(calendar_id),),
    ).fetchone()
    if row is None:
        return None
    return _hydrate_calendar_row(conn, row)


def create_calendar(
    conn: sqlite3.Connection,
    req: CalendarCreateRequest,
) -> CalendarProjectOut:
    fmt = normalize_format_preset(req.format_preset)
    vendor = normalize_vendor_profile(req.vendor_profile)
    theme = normalize_theme(req.theme)
    holidays_col = encode_holidays_country_storage(req.holidays_country, req.include_liturgical)

    cover_id = req.cover_asset_id
    seed_month_ids: list[int] | None = None
    if req.asset_ids:
        deduped = list(dict.fromkeys(int(a) for a in req.asset_ids))
        valid_set = _validate_asset_ids_exist(conn, deduped)
        valid_ordered = [a for a in deduped if a in valid_set]
        if valid_ordered:
            if cover_id is None:
                cover_id = valid_ordered[0]
            seed_month_ids = valid_ordered[1:13] if len(valid_ordered) > 1 else valid_ordered[:12]

    if cover_id is not None and cover_id not in _validate_asset_ids_exist(conn, [cover_id]):
        raise ValueError(f"Asset {cover_id} not found")

    base_months = _default_months_payload(
        req.year, req.start_month, seed_asset_ids=seed_month_ids
    )
    months_payload = _merge_months_payload(
        conn,
        year=req.year,
        start_month=req.start_month,
        existing_raw=base_months,
        incoming_raw=req.months,
    )
    events_payload = _normalize_custom_events_for_storage(req.custom_events)
    cover_meta: dict[str, Any] = {}
    if req.cover_title:
        cover_meta["title"] = req.cover_title
    if req.cover_caption:
        cover_meta["caption"] = req.cover_caption
    if req.cover_crop_x != 0.5 or req.cover_crop_y != 0.5 or req.cover_zoom != 1.0:
        cover_meta["crop_x"] = req.cover_crop_x
        cover_meta["crop_y"] = req.cover_crop_y
        cover_meta["zoom"] = req.cover_zoom

    row = conn.execute(
        """
        INSERT INTO calendar_projects (
            title, year, start_month, format_preset, vendor_profile,
            theme, week_start, holidays_country, custom_events_json,
            cover_asset_id, months_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING *
        """,
        (
            req.title.strip(),
            int(req.year),
            int(req.start_month),
            fmt,
            vendor,
            theme,
            req.week_start,
            holidays_col,
            json.dumps(events_payload, ensure_ascii=False, separators=(",", ":")),
            cover_id,
            _pack_months_json(months_payload, cover_meta),
        ),
    ).fetchone()
    assert row is not None
    return _hydrate_calendar_row(conn, row)


def update_calendar(
    conn: sqlite3.Connection,
    calendar_id: int,
    patch: CalendarUpdateRequest,
) -> CalendarProjectOut | None:
    existing = conn.execute(
        "SELECT * FROM calendar_projects WHERE id = ?",
        (int(calendar_id),),
    ).fetchone()
    if existing is None:
        return None

    fields = patch.model_fields_set
    new_title = patch.title.strip() if ("title" in fields and patch.title is not None) else str(existing["title"])
    new_year = int(patch.year) if ("year" in fields and patch.year is not None) else int(existing["year"])
    new_start_month = (
        int(patch.start_month)
        if ("start_month" in fields and patch.start_month is not None)
        else int(existing["start_month"])
    )
    new_fmt = (
        normalize_format_preset(patch.format_preset)
        if ("format_preset" in fields and patch.format_preset is not None)
        else str(existing["format_preset"])
    )
    new_vendor = (
        normalize_vendor_profile(patch.vendor_profile)
        if ("vendor_profile" in fields and patch.vendor_profile is not None)
        else str(existing["vendor_profile"])
    )
    new_theme = (
        normalize_theme(patch.theme)
        if ("theme" in fields and patch.theme is not None)
        else str(existing["theme"])
    )
    new_week_start = (
        patch.week_start
        if ("week_start" in fields and patch.week_start is not None)
        else str(existing["week_start"])
    )

    cur_base, cur_lit = parse_holidays_country_storage(str(existing["holidays_country"]))
    if "holidays_country" in fields and patch.holidays_country is not None:
        in_base, in_lit = parse_holidays_country_storage(patch.holidays_country)
        eff_base = in_base
        eff_lit = (
            bool(patch.include_liturgical)
            if ("include_liturgical" in fields and patch.include_liturgical is not None)
            else (in_lit or cur_lit)
        )
    else:
        eff_base = cur_base
        eff_lit = (
            bool(patch.include_liturgical)
            if ("include_liturgical" in fields and patch.include_liturgical is not None)
            else cur_lit
        )
    new_holidays_col = encode_holidays_country_storage(eff_base, eff_lit)

    if "cover_asset_id" in fields:
        new_cover = patch.cover_asset_id
        if new_cover is not None and new_cover not in _validate_asset_ids_exist(conn, [new_cover]):
            raise ValueError(f"Asset {new_cover} not found")
    else:
        new_cover = int(existing["cover_asset_id"]) if existing["cover_asset_id"] is not None else None

    if "custom_events" in fields and patch.custom_events is not None:
        new_events_json = json.dumps(
            _normalize_custom_events_for_storage(patch.custom_events),
            ensure_ascii=False,
            separators=(",", ":"),
        )
    else:
        new_events_json = str(existing["custom_events_json"])

    existing_months, existing_cover_meta = _unpack_months_json(existing["months_json"])
    cover_meta_changed = False
    for req_attr, meta_key in (
        ("cover_title", "title"),
        ("cover_caption", "caption"),
        ("cover_crop_x", "crop_x"),
        ("cover_crop_y", "crop_y"),
        ("cover_zoom", "zoom"),
    ):
        if req_attr in fields:
            val = getattr(patch, req_attr)
            if val is None:
                existing_cover_meta.pop(meta_key, None)
            else:
                existing_cover_meta[meta_key] = val
            cover_meta_changed = True

    if "months" in fields or "year" in fields or "start_month" in fields or cover_meta_changed:
        merged_months = _merge_months_payload(
            conn,
            year=new_year,
            start_month=new_start_month,
            existing_raw=existing_months,
            incoming_raw=patch.months if "months" in fields else None,
        )
        new_months_json = _pack_months_json(merged_months, existing_cover_meta)
    else:
        new_months_json = str(existing["months_json"])

    row = conn.execute(
        """
        UPDATE calendar_projects
        SET title = ?,
            year = ?,
            start_month = ?,
            format_preset = ?,
            vendor_profile = ?,
            theme = ?,
            week_start = ?,
            holidays_country = ?,
            custom_events_json = ?,
            cover_asset_id = ?,
            months_json = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        RETURNING *
        """,
        (
            new_title,
            new_year,
            new_start_month,
            new_fmt,
            new_vendor,
            new_theme,
            new_week_start,
            new_holidays_col,
            new_events_json,
            new_cover,
            new_months_json,
            int(calendar_id),
        ),
    ).fetchone()
    assert row is not None
    return _hydrate_calendar_row(conn, row)


def delete_calendar(conn: sqlite3.Connection, calendar_id: int) -> bool:
    cur = conn.execute("DELETE FROM calendar_projects WHERE id = ?", (int(calendar_id),))
    return cur.rowcount > 0


def apply_curated_picks_to_calendar(
    conn: sqlite3.Connection,
    calendar_id: int,
    *,
    cover_asset_id: int | None,
    month_picks: list[dict[str, Any]],
    cover_meta: dict[str, Any] | None = None,
) -> CalendarProjectOut | None:
    """Persist AI-curated cover & 12 monthly picks (with rationales & runner-ups) onto a calendar."""
    existing = conn.execute(
        "SELECT * FROM calendar_projects WHERE id = ?",
        (int(calendar_id),),
    ).fetchone()
    if existing is None:
        return None

    year = int(existing["year"])
    start_month = int(existing["start_month"])
    existing_months, existing_cover = _unpack_months_json(existing["months_json"])
    if isinstance(cover_meta, dict):
        existing_cover.update(cover_meta)

    merged = _merge_months_payload(
        conn,
        year=year,
        start_month=start_month,
        existing_raw=existing_months,
        incoming_raw=month_picks,
    )
    resolved_cover = cover_asset_id
    if resolved_cover is not None and resolved_cover not in _validate_asset_ids_exist(
        conn, [resolved_cover]
    ):
        resolved_cover = None

    row = conn.execute(
        """
        UPDATE calendar_projects
        SET cover_asset_id = COALESCE(?, cover_asset_id),
            months_json = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        RETURNING *
        """,
        (
            resolved_cover,
            _pack_months_json(merged, existing_cover),
            int(calendar_id),
        ),
    ).fetchone()
    assert row is not None
    return _hydrate_calendar_row(conn, row)
