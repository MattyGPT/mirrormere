"""Prompt-driven AI Print Studio Curator (Local Smarts & Cloud AI Director) for Photo Books & Calendars."""

from __future__ import annotations

import calendar as py_calendar
import contextlib
import json
import logging
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import httpx
import numpy as np
from pydantic import BaseModel, Field

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import calendars as calendars_q
from mirrormere.db.queries.collections import get_collection_assets
from mirrormere.db.queries.edits_cloud import (
    DEFAULT_OPENAI_COMPAT_BASE_URL,
    get_task_cloud_provider,
    provider_display_name,
    resolve_anthropic_reasoning_model,
    resolve_openai_compat_reasoning_model,
    secret_name_for_provider,
)
from mirrormere.db.queries.search import hybrid_search
from mirrormere.db.queries.settings import get_setting, is_offline_mode
from mirrormere.secrets import (
    get_secret,
)
from mirrormere.worker.handlers.cloud_gemini import (
    CloudTransport,
    apply_text_replacements,
    build_cloud_transport,
    build_pseudonym_maps,
)
from mirrormere.worker.handlers.vlm_local import (
    DEFAULT_LLAMA_BASE_URL,
    _read_setting_with_aliases,
    probe_llama_server,
)

logger = logging.getLogger(__name__)

MAX_PRINT_CURATOR_CANDIDATES = 250
MIN_PRINT_LONG_EDGE_PX = 800
NEAR_DUPLICATE_WINDOW_SEC = 6.0
MAX_RUNNER_UPS = 4
LOCAL_LLM_PROBE_TIMEOUT_S = 0.8
LOCAL_LLM_CHAT_TIMEOUT_S = 8.0

DEFAULT_EXCLUDED_SENSITIVE_TAGS: frozenset[str] = frozenset(
    {
        "bath",
        "bathtub",
        "lingerie",
        "underwear",
        "nudity",
        "nude",
        "naked",
        "nsfw",
        "shower",
        "toilet",
        "boudoir",
    }
)

_SCAN_PATH_TOKENS: tuple[str, ...] = (
    "screenshot",
    "screen_shot",
    "screen-shot",
    "screen shot",
    "receipt",
    "receipts",
    "scanned",
    "scans",
    "scan_",
    "_scan",
    "memes",
    "meme",
    "infographic",
    "document scan",
    "document_scan",
    "doc_scan",
    "whiteboard",
    "invoice",
    "tax_form",
    "tax form",
    "boarding_pass",
    "boarding pass",
    "ui_capture",
    "screengrab",
)

_SCAN_REGEX = re.compile(
    r"(?:^|[\s/_\-.])("
    + "|".join(re.escape(tok) for tok in _SCAN_PATH_TOKENS)
    + r")(?:$|[\s/_\-.0-9])",
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9']+")

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "best", "book", "by", "calendar",
        "create", "curate", "for", "from", "in", "into", "is", "it", "make", "me",
        "my", "of", "on", "or", "our", "photo", "photos", "pictures", "picks",
        "print", "review", "shots", "show", "that", "the", "this", "to", "top",
        "with", "year",
    }
)

_MONTH_NAMES: dict[int, str] = {m: py_calendar.month_name[m] for m in range(1, 13)}
_MONTH_NAME_TO_NUM: dict[str, int] = {
    **{py_calendar.month_name[m].lower(): m for m in range(1, 13)},
    **{py_calendar.month_abbr[m].lower(): m for m in range(1, 13)},
}

_SEASON_FOR_MONTH: dict[int, str] = {
    12: "winter",
    1: "winter",
    2: "winter",
    3: "spring",
    4: "spring",
    5: "spring",
    6: "summer",
    7: "summer",
    8: "summer",
    9: "autumn",
    10: "autumn",
    11: "autumn",
}

_SEASON_CUES: dict[str, frozenset[str]] = {
    "winter": frozenset(
        {
            "winter", "snow", "snowy", "frost", "ice", "icy", "ski", "skiing", "sled",
            "sledding", "fireplace", "cozy", "christmas", "xmas", "holiday", "holidays",
            "ornament", "lights", "new year", "coat", "scarf", "cabin", "snowman",
            "valentine", "cold",
        }
    ),
    "spring": frozenset(
        {
            "spring", "blossom", "blossoms", "flower", "flowers", "tulip", "cherry",
            "bloom", "blooming", "garden", "easter", "pastel", "meadow", "rain",
            "rainbow", "green", "sprout", "picnic", "park", "daffodil", "butterfly",
        }
    ),
    "summer": frozenset(
        {
            "summer", "beach", "ocean", "sea", "coast", "lake", "swim", "swimming",
            "pool", "sunny", "sunshine", "sun", "camping", "camp", "hike", "hiking",
            "trail", "mountain", "sunset", "barbecue", "bbq", "fireworks", "july",
            "boat", "kayak", "surf", "vacation", "ice cream", "pier", "water",
        }
    ),
    "autumn": frozenset(
        {
            "autumn", "fall", "foliage", "leaves", "leaf", "pumpkin", "pumpkins",
            "harvest", "halloween", "costume", "thanksgiving", "orchard", "apple",
            "apples", "sweater", "golden", "amber", "forest", "woods", "hayride",
            "corn", "maple",
        }
    ),
}

_MONTH_SPECIFIC_CUES: dict[int, frozenset[str]] = {
    1: frozenset({"new year", "january", "snow", "winter", "ski"}),
    2: frozenset({"valentine", "february", "winter", "snow", "heart", "cozy"}),
    3: frozenset({"march", "st patrick", "clover", "spring", "early spring"}),
    4: frozenset({"april", "easter", "blossom", "cherry", "tulip", "rain", "flower"}),
    5: frozenset({"may", "mother", "garden", "flowers", "meadow", "memorial"}),
    6: frozenset({"june", "father", "graduation", "summer", "lake", "beach"}),
    7: frozenset({"july", "fireworks", "independence", "beach", "summer", "camping"}),
    8: frozenset({"august", "vacation", "ocean", "lake", "sun", "hike", "mountain"}),
    9: frozenset({"september", "school", "autumn", "fall", "orchard", "harvest"}),
    10: frozenset({"october", "halloween", "pumpkin", "costume", "foliage", "autumn"}),
    11: frozenset({"november", "thanksgiving", "turkey", "feast", "leaves", "family"}),
    12: frozenset({"december", "christmas", "tree", "lights", "snow", "holiday", "nativity"}),
}

_CLOUD_BOOK_CURATOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["title_suggestion", "narrative_summary", "picks"],
    "properties": {
        "title_suggestion": {"type": "string"},
        "narrative_summary": {"type": "string"},
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["slot_key", "asset_id", "rationale"],
                "properties": {
                    "slot_key": {"type": "string"},
                    "spread_index": {"type": "integer"},
                    "template": {"type": "string"},
                    "title": {"type": "string"},
                    "caption": {"type": "string"},
                    "asset_id": {"type": "integer"},
                    "rationale": {"type": "string"},
                },
            },
        },
    },
}

_CLOUD_CALENDAR_CURATOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["title_suggestion", "narrative_summary", "picks"],
    "properties": {
        "title_suggestion": {"type": "string"},
        "narrative_summary": {"type": "string"},
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["slot_key", "asset_id", "rationale"],
                "properties": {
                    "slot_key": {"type": "string"},
                    "month": {"type": "integer"},
                    "year": {"type": "integer"},
                    "title": {"type": "string"},
                    "caption": {"type": "string"},
                    "asset_id": {"type": "integer"},
                    "rationale": {"type": "string"},
                },
            },
        },
    },
}


# ============================================================================
# Exceptions & Pydantic DTOs
# ============================================================================


class PrintCuratorOfflineError(PermissionError):
    """Raised when Cloud AI Director is invoked while Global Offline Mode is enabled."""


class PrintCuratorConfigError(ValueError):
    """Raised when Cloud AI Director is missing credentials or provider config."""


class PrintCurateRequest(BaseModel):
    prompt: str = Field(default="", max_length=1500)
    engine: Literal["local", "cloud"] = "local"
    target_spreads: int = Field(default=12, ge=2, le=60)
    collection_id: int | None = None
    folder_path: str | None = None
    library_id: int | None = None
    year: int | None = Field(default=None, ge=1900, le=2200)
    person_ids: list[int] = Field(default_factory=list)
    min_rating: int | None = Field(default=None, ge=0, le=5)
    exclude_clutter: bool = True
    exclude_blinks: bool = True
    exclude_scans: bool = True
    excluded_tags: list[str] = Field(default_factory=list)
    include_liturgical: bool = False
    apply: bool = True
    pseudonymize_people: bool = True
    selected_overrides: dict[str, int] | None = None
    override_picks: list[dict[str, Any]] | None = None


class PrintCurateRunnerUp(BaseModel):
    asset_id: int
    score: float
    rationale: str


class PrintCuratePick(BaseModel):
    slot_key: str
    month: int | None = None
    year: int | None = None
    spread_index: int | None = None
    template: str | None = None
    title: str = ""
    caption: str = ""
    asset_id: int
    rationale: str
    score: float
    runner_ups: list[PrintCurateRunnerUp] = Field(default_factory=list)


class PrintCurateResponse(BaseModel):
    engine_used: Literal["local", "cloud"]
    model_name: str
    candidate_count: int
    applied: bool
    title_suggestion: str
    narrative_summary: str
    picks: list[PrintCuratePick] = Field(default_factory=list)


@dataclass(slots=True)
class CandidatePhoto:
    asset_id: int
    library_id: int
    rel_path: str
    dir_path: str
    filename: str
    width: int
    height: int
    aspect_ratio: float
    captured_at_utc: str
    captured_ts: float
    captured_year: int
    captured_month: int
    captured_day: int
    rating: int
    flag: str
    is_favorite: bool
    burst_group_id: int | None
    sharpness_score: float | None
    aesthetic_score: float | None
    is_clutter_candidate: bool
    has_blinking_face: bool
    is_screenshot_or_doc: bool
    user_caption: str
    scene_summary: str
    tags: list[str] = field(default_factory=list)
    moods: list[str] = field(default_factory=list)
    dominant_colors: list[str] = field(default_factory=list)
    aesthetic_tier: int | None = None
    quality_sharpness: str | None = None
    quality_exposure: str | None = None
    quality_framing: str | None = None
    location_text: str = ""
    city_name: str = ""
    country_name: str = ""
    people: list[str] = field(default_factory=list)
    quality_score: float = 0.0
    relevance_score: float = 0.0
    combined_score: float = 0.0
    search_hit_rank: int | None = None

    @property
    def long_edge(self) -> int:
        return max(self.width, self.height)

    @property
    def orientation(self) -> Literal["landscape", "portrait", "square"]:
        if self.aspect_ratio >= 1.12:
            return "landscape"
        if self.aspect_ratio <= 0.89:
            return "portrait"
        return "square"

    @property
    def searchable_text(self) -> str:
        parts = [
            self.scene_summary,
            self.user_caption,
            self.location_text,
            " ".join(self.tags),
            " ".join(self.moods),
            " ".join(self.people),
            self.dir_path,
            self.filename,
        ]
        return " ".join(p for p in parts if p).lower()

    @property
    def date_key(self) -> str:
        return f"{self.captured_year:04d}-{self.captured_month:02d}-{self.captured_day:02d}"


# ============================================================================
# Pre-Filter, Quality Scoring & Diversity Round-Robin Interleaver
# ============================================================================


def _parse_json_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (json.JSONDecodeError, TypeError):
        pass
    return []


def _parse_iso_ts(raw: str | None) -> float:
    if not raw:
        return 0.0
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) >= 2]


def _has_sensitive_tag(cand: CandidatePhoto, excluded_set: frozenset[str]) -> bool:
    if not excluded_set:
        return False
    lower_tags = {t.lower().strip() for t in cand.tags}
    if lower_tags & excluded_set:
        return True
    # Whole-word check against summary, caption, filename, dir_path
    text = f"{cand.scene_summary} {cand.user_caption} {cand.rel_path}".lower()
    words = set(_TOKEN_RE.findall(text))
    return bool(words & excluded_set)


def _is_scan_or_screenshot(cand: CandidatePhoto) -> bool:
    if cand.is_screenshot_or_doc:
        return True
    if _SCAN_REGEX.search(cand.rel_path) or _SCAN_REGEX.search(cand.filename):
        return True
    if _SCAN_REGEX.search(cand.scene_summary):
        return True
    return any(_SCAN_REGEX.search(tag) for tag in cand.tags)


def _compute_quality_score(cand: CandidatePhoto) -> float:
    score = 0.0
    # Rating (0..5) -> up to 0.30
    score += (max(0, min(5, cand.rating)) / 5.0) * 0.30
    if cand.is_favorite:
        score += 0.10
    if cand.flag == "pick":
        score += 0.12

    # Aesthetic score (supports 0..10 or 0..1 scale) -> up to 0.24
    if cand.aesthetic_score is not None:
        norm_aes = cand.aesthetic_score / 10.0 if cand.aesthetic_score > 1.0 else cand.aesthetic_score
        score += max(0.0, min(1.0, norm_aes)) * 0.24
    elif cand.aesthetic_tier is not None:
        score += (max(1, min(5, cand.aesthetic_tier)) / 5.0) * 0.22
    else:
        score += 0.10

    # Sharpness -> up to 0.18
    if cand.sharpness_score is not None:
        norm_sharp = cand.sharpness_score / 100.0 if cand.sharpness_score > 1.0 else cand.sharpness_score
        score += max(0.0, min(1.0, norm_sharp)) * 0.18
    else:
        score += 0.08

    if cand.quality_sharpness == "sharp":
        score += 0.07
    elif cand.quality_sharpness in ("motion_blur", "out_of_focus"):
        score -= 0.18
    if cand.quality_framing == "strong":
        score += 0.05
    elif cand.quality_framing in ("clipped_subject", "cluttered"):
        score -= 0.08
    if cand.quality_exposure == "balanced":
        score += 0.04

    # High-resolution print readiness bonus
    if cand.long_edge >= 2400:
        score += 0.06
    elif cand.long_edge >= 1600:
        score += 0.03
    elif 0 < cand.long_edge < 1200:
        score -= 0.04

    # Slight boost when people or descriptive VLM summary exist (better storytelling)
    if cand.people:
        score += 0.04
    if cand.scene_summary:
        score += 0.02

    return round(max(0.0, score), 5)


def _orientation_fit_bonus(
    cand: CandidatePhoto,
    preferred: Literal["landscape", "portrait", "square", "any"],
) -> float:
    if preferred == "any":
        return 0.0
    if cand.orientation == preferred:
        return 0.12
    if preferred == "square" and cand.orientation == "landscape":
        return 0.04
    if cand.orientation == "square":
        return 0.04
    return -0.04


def _compute_prompt_relevance_map(
    conn: sqlite3.Connection,
    prompt: str,
    *,
    library_id: int | None = None,
    year: int | None = None,
    person_ids: list[int] | None = None,
    min_rating: int | None = None,
    exclude_clutter: bool = True,
    exclude_blinks: bool = True,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
) -> dict[int, tuple[float, int]]:
    """Run Hybrid Search (FTS5 + optional text/CLIP vectors) to score prompt relevance."""
    cleaned = (prompt or "").strip()
    if not cleaned:
        return {}

    q_vec: bytes | None = None
    v_vec: bytes | None = None
    if query_embedder is not None:
        with contextlib.suppress(Exception):
            raw = query_embedder(cleaned)
            if raw is not None:
                q_vec = (
                    bytes(raw)
                    if isinstance(raw, (bytes, bytearray, memoryview))
                    else np.asarray(raw, dtype=np.float32).tobytes()
                )
    if visual_query_embedder is not None:
        with contextlib.suppress(Exception):
            raw_v = visual_query_embedder(cleaned)
            if raw_v is not None:
                v_vec = (
                    bytes(raw_v)
                    if isinstance(raw_v, (bytes, bytearray, memoryview))
                    else np.asarray(raw_v, dtype=np.float32).tobytes()
                )

    try:
        res = hybrid_search(
            conn,
            q=cleaned,
            mode="hybrid" if (q_vec or v_vec) else "keyword",
            query_vector=q_vec,
            visual_query_vector=v_vec,
            year_min=year,
            year_max=year,
            min_rating=min_rating,
            media_type="photo",
            library_id=library_id,
            person_ids=person_ids or None,
            exclude_blinks=exclude_blinks,
            exclude_clutter=exclude_clutter,
            limit=MAX_PRINT_CURATOR_CANDIDATES,
        )
    except Exception as exc:
        logger.debug("hybrid_search fallback during print curation: %s", exc)
        return {}

    ranks: dict[int, tuple[float, int]] = {}
    total = max(1, len(res.items))
    for idx, item in enumerate(res.items, start=1):
        # Smooth rank decay in [0.25, 1.0]
        rank_score = 1.0 - (idx - 1) / (total * 1.35)
        ranks[int(item.asset.id)] = (max(0.20, min(1.0, rank_score)), idx)
    return ranks


def _load_filtered_candidates(
    conn: sqlite3.Connection,
    req: PrintCurateRequest,
    *,
    allowed_asset_ids: list[int] | None = None,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
    max_candidates: int = MAX_PRINT_CURATOR_CANDIDATES,
) -> list[CandidatePhoto]:
    """Fetch, quality-filter, burst-collapse, rank, and round-robin interleave up to 250 candidates."""
    clauses: list[str] = [
        "a.status = 'active'",
        "a.media_type = 'photo'",
        "COALESCE(a.flag, 'none') != 'reject'",
    ]
    params: list[Any] = []

    scoped_ids: list[int] | None = None
    if allowed_asset_ids is not None:
        scoped_ids = list(dict.fromkeys(int(x) for x in allowed_asset_ids))
    if req.collection_id is not None:
        col_page = get_collection_assets(conn, int(req.collection_id), limit=5000)
        if col_page is None:
            raise ValueError(f"Collection {req.collection_id} not found")
        col_ids = [int(it.id) for it in col_page.items]
        if scoped_ids is not None:
            col_set = set(col_ids)
            scoped_ids = [aid for aid in scoped_ids if aid in col_set]
        else:
            scoped_ids = col_ids

    if scoped_ids is not None:
        if not scoped_ids:
            return []
        ph = ",".join("?" for _ in scoped_ids)
        clauses.append(f"a.id IN ({ph})")
        params.extend(scoped_ids)

    if req.library_id is not None:
        clauses.append("a.library_id = ?")
        params.append(int(req.library_id))

    if req.year is not None:
        clauses.append("a.captured_year = ?")
        params.append(int(req.year))

    if req.folder_path and req.folder_path.strip():
        clean_dir = req.folder_path.strip().strip("/")
        clauses.append("(a.dir_path = ? OR a.dir_path LIKE ?)")
        params.extend([clean_dir, f"{clean_dir}/%"])

    if req.min_rating is not None and req.min_rating > 0:
        clauses.append("COALESCE(a.rating, 0) >= ?")
        params.append(int(req.min_rating))

    if req.person_ids:
        pid_list = list(dict.fromkeys(int(p) for p in req.person_ids))
        ph = ",".join("?" for _ in pid_list)
        clauses.append(
            f"""
            EXISTS (
                SELECT 1 FROM face_detections fd_p
                WHERE fd_p.asset_id = a.id
                  AND fd_p.person_id IN ({ph})
                  AND fd_p.assignment_state IN ('user_confirmed', 'auto_assigned')
            )
            """
        )
        params.extend(pid_list)

    where_sql = " AND ".join(clauses)
    rows = conn.execute(
        f"""
        SELECT
            a.id,
            a.library_id,
            a.rel_path,
            a.dir_path,
            a.filename,
            a.width,
            a.height,
            a.aspect_ratio,
            a.captured_at_utc,
            a.captured_year,
            a.captured_month,
            a.captured_day,
            a.rating,
            a.flag,
            a.is_favorite,
            a.burst_group_id,
            a.sharpness_score,
            a.aesthetic_score,
            a.is_clutter_candidate,
            a.user_caption,
            v.scene_summary,
            v.tags_json,
            v.objects_json,
            v.mood_json,
            v.dominant_colors_json,
            v.aesthetic_tier,
            v.quality_sharpness,
            v.quality_exposure,
            v.quality_framing,
            v.is_screenshot_or_doc,
            l.city_name,
            l.admin1_name,
            l.country_name,
            l.display_path,
            EXISTS (
                SELECT 1 FROM face_detections fd_b
                WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1
            ) AS has_blinking_face
        FROM assets a
        LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
        LEFT JOIN asset_locations l ON l.asset_id = a.id
        WHERE {where_sql}
        ORDER BY COALESCE(a.rating, 0) DESC,
                 COALESCE(a.aesthetic_score, 0) DESC,
                 COALESCE(a.sharpness_score, 0) DESC,
                 a.captured_at_utc DESC
        LIMIT 4000
        """,
        params,
    ).fetchall()

    if not rows:
        return []

    raw_ids = [int(r["id"]) for r in rows]

    # Hydrate asset tags and confirmed people in bulk (chunked <= 900 SQL vars)
    tags_by_asset: dict[int, list[str]] = defaultdict(list)
    people_by_asset: dict[int, list[str]] = defaultdict(list)
    for start in range(0, len(raw_ids), 900):
        chunk = raw_ids[start : start + 900]
        ph = ",".join("?" for _ in chunk)
        for tr in conn.execute(
            f"""
            SELECT at.asset_id, t.slug, t.display_name
            FROM asset_tags at
            JOIN tags t ON t.id = at.tag_id
            WHERE at.asset_id IN ({ph})
            """,
            chunk,
        ).fetchall():
            aid = int(tr["asset_id"])
            for val in (tr["slug"], tr["display_name"]):
                if val and str(val).strip():
                    tags_by_asset[aid].append(str(val).strip())

        for pr in conn.execute(
            f"""
            SELECT DISTINCT fd.asset_id, p.display_name
            FROM face_detections fd
            JOIN people p ON p.id = fd.person_id
            WHERE fd.asset_id IN ({ph})
              AND fd.assignment_state IN ('user_confirmed', 'auto_assigned')
              AND p.display_name IS NOT NULL
              AND TRIM(p.display_name) != ''
              AND p.is_hidden = 0
              AND p.merged_into_person_id IS NULL
            ORDER BY p.display_name ASC
            """,
            chunk,
        ).fetchall():
            people_by_asset[int(pr["asset_id"])].append(str(pr["display_name"]).strip())

    excluded_sensitive = DEFAULT_EXCLUDED_SENSITIVE_TAGS | frozenset(
        t.strip().lower() for t in req.excluded_tags if t and t.strip()
    )

    all_cands: list[CandidatePhoto] = []
    for r in rows:
        aid = int(r["id"])
        w = int(r["width"] or 0)
        h = int(r["height"] or 0)
        aspect = float(r["aspect_ratio"]) if r["aspect_ratio"] else (w / h if h > 0 else 1.5)
        vlm_tags = _parse_json_str_list(r["tags_json"]) + _parse_json_str_list(r["objects_json"])
        merged_tags = list(dict.fromkeys([*tags_by_asset.get(aid, []), *vlm_tags]))
        loc_parts = [p for p in (r["city_name"], r["admin1_name"], r["country_name"]) if p]
        loc_text = str(r["display_path"] or ", ".join(str(p) for p in loc_parts))

        cand = CandidatePhoto(
            asset_id=aid,
            library_id=int(r["library_id"]),
            rel_path=str(r["rel_path"] or ""),
            dir_path=str(r["dir_path"] or ""),
            filename=str(r["filename"] or ""),
            width=w,
            height=h,
            aspect_ratio=aspect,
            captured_at_utc=str(r["captured_at_utc"] or ""),
            captured_ts=_parse_iso_ts(r["captured_at_utc"]),
            captured_year=int(r["captured_year"] or 2025),
            captured_month=max(1, min(12, int(r["captured_month"] or 1))),
            captured_day=max(1, min(31, int(r["captured_day"] or 1))),
            rating=int(r["rating"] or 0),
            flag=str(r["flag"] or "none"),
            is_favorite=bool(r["is_favorite"]),
            burst_group_id=int(r["burst_group_id"]) if r["burst_group_id"] is not None else None,
            sharpness_score=float(r["sharpness_score"]) if r["sharpness_score"] is not None else None,
            aesthetic_score=float(r["aesthetic_score"]) if r["aesthetic_score"] is not None else None,
            is_clutter_candidate=bool(r["is_clutter_candidate"]),
            has_blinking_face=bool(r["has_blinking_face"]),
            is_screenshot_or_doc=bool(r["is_screenshot_or_doc"]) if r["is_screenshot_or_doc"] is not None else False,
            user_caption=str(r["user_caption"] or "").strip(),
            scene_summary=str(r["scene_summary"] or "").strip(),
            tags=merged_tags,
            moods=_parse_json_str_list(r["mood_json"]),
            dominant_colors=_parse_json_str_list(r["dominant_colors_json"]),
            aesthetic_tier=int(r["aesthetic_tier"]) if r["aesthetic_tier"] is not None else None,
            quality_sharpness=str(r["quality_sharpness"]) if r["quality_sharpness"] else None,
            quality_exposure=str(r["quality_exposure"]) if r["quality_exposure"] else None,
            quality_framing=str(r["quality_framing"]) if r["quality_framing"] else None,
            location_text=loc_text,
            city_name=str(r["city_name"] or ""),
            country_name=str(r["country_name"] or ""),
            people=people_by_asset.get(aid, []),
        )

        # Quality & safety pre-filters
        if req.exclude_clutter and cand.is_clutter_candidate:
            continue
        if req.exclude_blinks and cand.has_blinking_face:
            continue
        if req.exclude_scans and _is_scan_or_screenshot(cand):
            continue
        if _has_sensitive_tag(cand, excluded_sensitive):
            continue

        cand.quality_score = _compute_quality_score(cand)
        all_cands.append(cand)

    if not all_cands:
        return []

    # Low-resolution exclusion (<800px long edge unless the library ONLY has smaller images)
    hi_res = [c for c in all_cands if c.long_edge >= MIN_PRINT_LONG_EDGE_PX or c.long_edge == 0]
    if hi_res:
        all_cands = hi_res

    # Prompt relevance scoring (Hybrid Search FTS5/vector + keyword/location/person/month overlap)
    search_hits = _compute_prompt_relevance_map(
        conn,
        req.prompt,
        library_id=req.library_id,
        year=req.year,
        person_ids=req.person_ids,
        min_rating=req.min_rating,
        exclude_clutter=req.exclude_clutter,
        exclude_blinks=req.exclude_blinks,
        query_embedder=query_embedder,
        visual_query_embedder=visual_query_embedder,
    )
    prompt_tokens = [t for t in _tokenize(req.prompt) if t not in _STOP_WORDS]
    prompt_months = {
        _MONTH_NAME_TO_NUM[t] for t in _tokenize(req.prompt) if t in _MONTH_NAME_TO_NUM
    }
    prompt_seasons = {
        s
        for s in ("winter", "spring", "summer", "autumn")
        if s in _tokenize(req.prompt) or (s == "autumn" and "fall" in _tokenize(req.prompt))
    }

    for cand in all_cands:
        rel = 0.0
        if cand.asset_id in search_hits:
            hit_score, hit_rank = search_hits[cand.asset_id]
            rel = max(rel, hit_score)
            cand.search_hit_rank = hit_rank

        if prompt_tokens:
            hay = cand.searchable_text
            hay_words = set(_TOKEN_RE.findall(hay))
            matched = sum(1 for tok in prompt_tokens if tok in hay_words or tok in hay)
            if matched > 0:
                kw_score = min(1.0, matched / max(1.0, min(len(prompt_tokens), 4)))
                rel = max(rel, kw_score * 0.85) + min(0.15, kw_score * 0.15)
        if prompt_months and cand.captured_month in prompt_months:
            rel = min(1.0, rel + 0.25)
        if prompt_seasons and _SEASON_FOR_MONTH.get(cand.captured_month) in prompt_seasons:
            rel = min(1.0, rel + 0.20)

        cand.relevance_score = round(min(1.0, rel), 5)
        if req.prompt.strip():
            cand.combined_score = round(cand.quality_score * 0.58 + cand.relevance_score * 0.42, 5)
        else:
            cand.combined_score = cand.quality_score

    # Collapse burst groups: keep the single highest-scoring (sharpest + aesthetic + rating) frame per burst
    burst_best: dict[int, CandidatePhoto] = {}
    non_burst: list[CandidatePhoto] = []
    for cand in all_cands:
        if cand.burst_group_id is None:
            non_burst.append(cand)
            continue
        prev = burst_best.get(cand.burst_group_id)
        if prev is None or (cand.combined_score, cand.sharpness_score or 0.0, cand.asset_id) > (
            prev.combined_score,
            prev.sharpness_score or 0.0,
            prev.asset_id,
        ):
            burst_best[cand.burst_group_id] = cand

    collapsed = non_burst + list(burst_best.values())

    # Deduplicate near-identical timestamps (rapid-fire shots within 6 seconds in same folder/day)
    collapsed.sort(key=lambda c: (c.dir_path, c.captured_ts, -c.combined_score, c.asset_id))
    deduped: list[CandidatePhoto] = []
    cluster: list[CandidatePhoto] = []
    for cand in collapsed:
        if (
            cluster
            and cand.dir_path == cluster[-1].dir_path
            and cand.captured_ts > 0
            and cluster[-1].captured_ts > 0
            and abs(cand.captured_ts - cluster[-1].captured_ts) <= NEAR_DUPLICATE_WINDOW_SEC
        ):
            cluster.append(cand)
        else:
            if cluster:
                deduped.append(
                    max(
                        cluster,
                        key=lambda c: (c.combined_score, c.sharpness_score or 0.0, -c.asset_id),
                    )
                )
            cluster = [cand]
    if cluster:
        deduped.append(
            max(cluster, key=lambda c: (c.combined_score, c.sharpness_score or 0.0, -c.asset_id))
        )

    # Diversity round-robin interleaving across months / dates / events / people (up to 250 candidates)
    buckets: dict[tuple[int, int, str, str], list[CandidatePhoto]] = defaultdict(list)
    for cand in deduped:
        person_key = cand.people[0].lower() if cand.people else ""
        event_key = cand.dir_path.lower() or cand.city_name.lower() or cand.date_key
        bkey = (cand.captured_year, cand.captured_month, cand.date_key, f"{event_key}|{person_key}")
        buckets[bkey].append(cand)

    for items in buckets.values():
        items.sort(key=lambda c: (-c.combined_score, -c.quality_score, c.asset_id))

    # Order buckets to maximize month diversity first, then highest bucket score
    by_month_buckets: dict[int, list[list[CandidatePhoto]]] = defaultdict(list)
    for bkey, items in buckets.items():
        by_month_buckets[bkey[1]].append(items)
    for m_list in by_month_buckets.values():
        m_list.sort(key=lambda lst: -lst[0].combined_score)

    # Round-robin across months, and within each month round-robin across date/event/person buckets
    interleaved: list[CandidatePhoto] = []
    seen_ids: set[int] = set()
    active_months = sorted(
        by_month_buckets.keys(),
        key=lambda m: -by_month_buckets[m][0][0].combined_score,
    )
    month_bucket_ptrs: dict[int, int] = {m: 0 for m in active_months}

    while len(interleaved) < max_candidates:
        progressed = False
        for m in active_months:
            m_buckets = by_month_buckets[m]
            if not m_buckets:
                continue
            # Scan starting from pointer for next bucket with remaining items
            for offset in range(len(m_buckets)):
                b_idx = (month_bucket_ptrs[m] + offset) % len(m_buckets)
                if m_buckets[b_idx]:
                    pick = m_buckets[b_idx].pop(0)
                    month_bucket_ptrs[m] = (b_idx + 1) % len(m_buckets)
                    if pick.asset_id not in seen_ids:
                        seen_ids.add(pick.asset_id)
                        interleaved.append(pick)
                        progressed = True
                    break
            if len(interleaved) >= max_candidates:
                break
        if not progressed:
            break

    return interleaved[:max_candidates]


def prefilter_book_candidate_ids(
    conn: sqlite3.Connection,
    asset_ids: list[int],
    *,
    prompt: str = "",
    max_candidates: int = MAX_PRINT_CURATOR_CANDIDATES,
) -> list[int]:
    """Pre-filter and rank a list of candidate IDs down to at most `max_candidates` (250) diverse photos."""
    req = PrintCurateRequest(prompt=prompt, engine="local", apply=False)
    cands = _load_filtered_candidates(
        conn,
        req,
        allowed_asset_ids=asset_ids,
        max_candidates=max_candidates,
    )
    if cands:
        return [c.asset_id for c in cands]
    return list(dict.fromkeys(int(x) for x in asset_ids))[:max_candidates]


# ============================================================================
# Rationale & Title Helpers + Optional Local LLM Polish
# ============================================================================


def _build_shot_rationale(
    cand: CandidatePhoto,
    *,
    target_month: int | None = None,
    season_matches: list[str] | None = None,
    prompt_tokens: list[str] | None = None,
    role_note: str | None = None,
) -> str:
    reasons: list[str] = []
    if role_note:
        reasons.append(role_note)
    if target_month is not None:
        m_name = _MONTH_NAMES[target_month]
        if cand.captured_month == target_month:
            reasons.append(f"Captured in {m_name} {cand.captured_year}")
        elif _SEASON_FOR_MONTH.get(cand.captured_month) == _SEASON_FOR_MONTH.get(target_month):
            reasons.append(
                f"Matches {_SEASON_FOR_MONTH[target_month]} mood ({_MONTH_NAMES[cand.captured_month]})"
            )
    if season_matches:
        reasons.append(f"seasonal cues: {', '.join(season_matches[:2])}")
    if prompt_tokens and cand.relevance_score >= 0.35:
        reasons.append("strong prompt match")
    if cand.rating >= 4:
        reasons.append(f"{cand.rating}★ rated")
    elif cand.is_favorite or cand.flag == "pick":
        reasons.append("starred pick")
    if cand.people:
        reasons.append(f"features {', '.join(cand.people[:2])}")
    if cand.location_text:
        reasons.append(cand.location_text[:48])
    if cand.orientation == "landscape" and cand.long_edge >= 2000:
        reasons.append("high-res landscape framing")
    elif cand.orientation == "portrait":
        reasons.append("vertical portrait composition")
    if not reasons:
        reasons.append("high sharpness & tonal balance")
    return " · ".join(reasons[:4])


def _short_title_for_photo(cand: CandidatePhoto, *, fallback: str) -> str:
    if cand.city_name and cand.country_name:
        return f"{cand.city_name}, {cand.country_name}"[:80]
    if cand.city_name:
        return cand.city_name[:80]
    if cand.user_caption:
        return cand.user_caption[:80]
    if cand.scene_summary:
        first_clause = re.split(r"[.!?\n]", cand.scene_summary)[0].strip()
        if first_clause:
            return first_clause[:72]
    return fallback


def _short_caption_for_photo(cand: CandidatePhoto) -> str:
    if cand.user_caption:
        return cand.user_caption[:140]
    if cand.scene_summary:
        return cand.scene_summary[:140]
    parts: list[str] = []
    if cand.people:
        parts.append(", ".join(cand.people[:3]))
    if cand.location_text:
        parts.append(cand.location_text)
    parts.append(f"{_MONTH_NAMES[cand.captured_month]} {cand.captured_year}")
    return " — ".join(p for p in parts if p)[:140]


def _maybe_polish_with_local_llm(
    db: Database,
    *,
    mode: Literal["book", "calendar"],
    prompt: str,
    title_suggestion: str,
    narrative_summary: str,
    picks: list[PrintCuratePick],
    cand_by_id: dict[int, CandidatePhoto],
    probe_llama: bool = True,
) -> tuple[str, str, str]:
    """Optionally polish titles & rationales via local llama-server / Ollama (instant deterministic fallback)."""
    if not probe_llama or not picks:
        return title_suggestion, narrative_summary, "local-smarts-v5"

    with db.read_conn() as rconn:
        base_url = _read_setting_with_aliases(
            rconn,
            ("llama_server_url", "vlm_base_url", "local_llm_url"),
            DEFAULT_LLAMA_BASE_URL,
        ).strip()
        if not base_url:
            return title_suggestion, narrative_summary, "local-smarts-v5"

    try:
        probe = probe_llama_server(base_url, timeout_s=LOCAL_LLM_PROBE_TIMEOUT_S)
        if not probe.reachable or not probe.models:
            return title_suggestion, narrative_summary, "local-smarts-v5"
        model_id = probe.models[0].id
    except Exception:
        return title_suggestion, narrative_summary, "local-smarts-v5"

    compact_slots = []
    for p in picks[:18]:
        c = cand_by_id.get(p.asset_id)
        compact_slots.append(
            {
                "slot_key": p.slot_key,
                "month": p.month,
                "date": c.date_key if c else "",
                "summary": (c.scene_summary[:110] if c else ""),
                "location": (c.location_text[:60] if c else ""),
                "people": (c.people[:3] if c else []),
                "current_title": p.title,
            }
        )

    sys_msg = (
        "You are an editorial photo print curator. Return strictly valid JSON with "
        "`title_suggestion`, `narrative_summary`, and `slots` (array of `{slot_key, title, caption, rationale}`). "
        "Keep titles under 6 words and rationales concise."
    )
    user_msg = json.dumps(
        {
            "mode": mode,
            "user_prompt": prompt or "Editorial family highlights",
            "draft_title": title_suggestion,
            "slots": compact_slots,
        },
        ensure_ascii=False,
    )

    try:
        resp = httpx.post(
            f"{base_url.rstrip('/')}/v1/chat/completions",
            json={
                "model": model_id,
                "temperature": 0.4,
                "max_tokens": 900,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_msg},
                ],
            },
            timeout=LOCAL_LLM_CHAT_TIMEOUT_S,
        )
        if resp.status_code != 200:
            return title_suggestion, narrative_summary, "local-smarts-v5"
        body = resp.json()
        content = str(body["choices"][0]["message"]["content"]).strip()
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            return title_suggestion, narrative_summary, "local-smarts-v5"

        new_title = str(parsed.get("title_suggestion") or title_suggestion).strip()[:120] or title_suggestion
        new_summary = (
            str(parsed.get("narrative_summary") or narrative_summary).strip()[:400] or narrative_summary
        )
        slot_updates = parsed.get("slots")
        if isinstance(slot_updates, list):
            by_key = {
                str(s["slot_key"]): s
                for s in slot_updates
                if isinstance(s, dict) and s.get("slot_key")
            }
            for p in picks:
                upd = by_key.get(p.slot_key)
                if not upd:
                    continue
                if upd.get("title") and str(upd["title"]).strip():
                    p.title = str(upd["title"]).strip()[:120]
                if upd.get("caption") and str(upd["caption"]).strip():
                    p.caption = str(upd["caption"]).strip()[:200]
                if upd.get("rationale") and str(upd["rationale"]).strip():
                    p.rationale = str(upd["rationale"]).strip()[:280]
        return new_title, new_summary, f"local-smarts-v5+{model_id}"
    except Exception:
        return title_suggestion, narrative_summary, "local-smarts-v5"


# ============================================================================
# Local Smarts Curation: Calendars & Photo Books
# ============================================================================


def _score_candidate_for_calendar_month(
    cand: CandidatePhoto,
    *,
    month: int,
    preferred_orientation: Literal["landscape", "square", "portrait"],
    used_dates: set[str],
) -> tuple[float, list[str]]:
    season = _SEASON_FOR_MONTH[month]
    hay = cand.searchable_text
    hay_words = set(_TOKEN_RE.findall(hay))

    season_cues = _SEASON_CUES[season]
    month_cues = _MONTH_SPECIFIC_CUES[month]
    matched_cues = sorted(
        (c for c in (month_cues | season_cues) if (c in hay_words or (" " in c and c in hay))),
        key=lambda w: (0 if w in month_cues else 1, w),
    )

    score = cand.combined_score
    # Exact capture month match is the strongest signal
    if cand.captured_month == month:
        score += 0.48
    elif _SEASON_FOR_MONTH.get(cand.captured_month) == season:
        score += 0.18

    # Seasonal / holiday summary & tag cues
    if matched_cues:
        score += min(0.22, 0.10 + 0.04 * len(matched_cues))

    score += _orientation_fit_bonus(cand, preferred_orientation)

    # Diversity: avoid picking multiple months from the exact same day
    if cand.date_key in used_dates:
        score -= 0.22

    return round(max(0.01, score), 4), matched_cues


def _curate_calendar_local(
    candidates: list[CandidatePhoto],
    *,
    calendar_proj: calendars_q.CalendarProjectOut,
    req: PrintCurateRequest,
) -> tuple[str, str, list[PrintCuratePick]]:
    fmt_spec = calendars_q.CALENDAR_FORMAT_SPECS[calendar_proj.format_preset]
    pref_orient = fmt_spec.preferred_orientation
    prompt_tokens = [t for t in _tokenize(req.prompt) if t not in _STOP_WORDS]

    used_ids: set[int] = set()
    used_dates: set[str] = set()
    picks: list[PrintCuratePick] = []

    # 1. Cover hero pick (strongest overall + high-res + orientation fit)
    cover_ranked = sorted(
        candidates,
        key=lambda c: (
            -(
                c.combined_score
                + _orientation_fit_bonus(c, pref_orient)
                + (0.06 if c.long_edge >= 2400 else 0.0)
            ),
            c.asset_id,
        ),
    )
    if cover_ranked:
        hero = cover_ranked[0]
        hero_score = round(
            hero.combined_score
            + _orientation_fit_bonus(hero, pref_orient)
            + (0.06 if hero.long_edge >= 2400 else 0.0),
            4,
        )
        used_ids.add(hero.asset_id)
        used_dates.add(hero.date_key)
        cover_runners = [
            PrintCurateRunnerUp(
                asset_id=rc.asset_id,
                score=round(rc.combined_score + _orientation_fit_bonus(rc, pref_orient), 4),
                rationale=_build_shot_rationale(
                    rc, prompt_tokens=prompt_tokens, role_note="Alternate cover hero"
                ),
            )
            for rc in cover_ranked[1 : 1 + MAX_RUNNER_UPS]
        ]
        picks.append(
            PrintCuratePick(
                slot_key="cover",
                month=None,
                year=calendar_proj.year,
                title=calendar_proj.title or f"{calendar_proj.year} Year in Review",
                caption=_short_caption_for_photo(hero),
                asset_id=hero.asset_id,
                rationale=_build_shot_rationale(
                    hero, prompt_tokens=prompt_tokens, role_note="Hero cover frame"
                ),
                score=hero_score,
                runner_ups=cover_runners,
            )
        )

    # 2. 12 Monthly slots matched to month + season + holiday cues with diverse unused fallback
    for yr, mo in calendars_q.iter_calendar_months(calendar_proj.year, calendar_proj.start_month):
        remaining = [c for c in candidates if c.asset_id not in used_ids]
        pool = remaining if remaining else candidates
        if not pool:
            break

        scored = []
        for cand in pool:
            sc, cues = _score_candidate_for_calendar_month(
                cand,
                month=mo,
                preferred_orientation=pref_orient,
                used_dates=used_dates,
            )
            scored.append((sc, cues, cand))
        scored.sort(key=lambda item: (-item[0], item[2].asset_id))

        best_sc, best_cues, best_cand = scored[0]
        used_ids.add(best_cand.asset_id)
        used_dates.add(best_cand.date_key)

        runners: list[PrintCurateRunnerUp] = []
        for r_sc, r_cues, r_cand in scored[1:]:
            if r_cand.asset_id == best_cand.asset_id:
                continue
            runners.append(
                PrintCurateRunnerUp(
                    asset_id=r_cand.asset_id,
                    score=r_sc,
                    rationale=_build_shot_rationale(
                        r_cand,
                        target_month=mo,
                        season_matches=r_cues,
                        prompt_tokens=prompt_tokens,
                    ),
                )
            )
            if len(runners) >= MAX_RUNNER_UPS:
                break

        m_name = _MONTH_NAMES[mo]
        m_title = f"{m_name} — {_short_title_for_photo(best_cand, fallback=_SEASON_FOR_MONTH[mo].title())}"
        picks.append(
            PrintCuratePick(
                slot_key=f"month_{mo}",
                month=mo,
                year=yr,
                title=m_title[:120],
                caption=_short_caption_for_photo(best_cand),
                asset_id=best_cand.asset_id,
                rationale=_build_shot_rationale(
                    best_cand,
                    target_month=mo,
                    season_matches=best_cues,
                    prompt_tokens=prompt_tokens,
                ),
                score=best_sc,
                runner_ups=runners,
            )
        )

    title_suggestion = (
        f"{calendar_proj.year} {req.prompt.strip().title()[:48]}"
        if req.prompt.strip()
        else f"{calendar_proj.year} Calendar — Seasonal Highlights"
    )
    narrative_summary = (
        f"Curated {len(picks)} seasonal frames for {calendar_proj.year} from {len(candidates)} "
        f"quality-filtered candidates with up to {MAX_RUNNER_UPS} runner-ups per month."
    )
    return title_suggestion[:120], narrative_summary, picks


def _curate_book_local(
    candidates: list[CandidatePhoto],
    *,
    book_title: str,
    req: PrintCurateRequest,
) -> tuple[str, str, list[PrintCuratePick]]:
    prompt_tokens = [t for t in _tokenize(req.prompt) if t not in _STOP_WORDS]
    target_spreads = max(2, min(60, int(req.target_spreads)))

    # Select Cover Hero first (prefers high-res landscape)
    cover_ranked = sorted(
        candidates,
        key=lambda c: (
            -(
                c.combined_score
                + _orientation_fit_bonus(c, "landscape")
                + (0.06 if c.long_edge >= 2400 else 0.0)
            ),
            c.asset_id,
        ),
    )
    if not cover_ranked:
        return book_title, "No eligible candidate photos found.", []

    cover_cand = cover_ranked[0]
    used_ids: set[int] = {cover_cand.asset_id}
    picks: list[PrintCuratePick] = [
        PrintCuratePick(
            slot_key="cover",
            spread_index=0,
            template="cover",
            title=book_title or "Photo Book",
            caption=_short_caption_for_photo(cover_cand),
            asset_id=cover_cand.asset_id,
            rationale=_build_shot_rationale(
                cover_cand, prompt_tokens=prompt_tokens, role_note="Hero cover spread"
            ),
            score=round(cover_cand.combined_score + _orientation_fit_bonus(cover_cand, "landscape"), 4),
            runner_ups=[
                PrintCurateRunnerUp(
                    asset_id=rc.asset_id,
                    score=round(rc.combined_score + _orientation_fit_bonus(rc, "landscape"), 4),
                    rationale=_build_shot_rationale(
                        rc, prompt_tokens=prompt_tokens, role_note="Alternate cover hero"
                    ),
                )
                for rc in cover_ranked[1 : 1 + MAX_RUNNER_UPS]
            ],
        )
    ]

    # Pick interior photo pool (~1.8x target interior spreads for rich mix of 1up/2up/4up)
    interior_spreads_target = max(1, target_spreads - 1)
    desired_photos = min(len(candidates) - 1, max(interior_spreads_target, int(interior_spreads_target * 1.9)))
    remaining_ranked = [c for c in candidates if c.asset_id not in used_ids]

    # Select top diverse subset and sort chronologically for natural story flow
    selected_interior = remaining_ranked[:desired_photos]
    selected_interior.sort(key=lambda c: (c.captured_ts, c.asset_id))
    runner_pool = [c for c in remaining_ranked if c.asset_id not in {x.asset_id for x in selected_interior}]

    def _pick_runners_for_slot(
        chosen: CandidatePhoto,
        preferred_orient: Literal["landscape", "portrait", "square", "any"],
    ) -> list[PrintCurateRunnerUp]:
        pool_for_ru = [c for c in (runner_pool + remaining_ranked) if c.asset_id != chosen.asset_id]
        seen_ru: set[int] = set()
        scored_ru: list[tuple[float, CandidatePhoto]] = []
        for cand in pool_for_ru:
            if cand.asset_id in seen_ru:
                continue
            seen_ru.add(cand.asset_id)
            bonus = _orientation_fit_bonus(cand, preferred_orient)
            if cand.captured_month == chosen.captured_month:
                bonus += 0.12
            if cand.city_name and cand.city_name == chosen.city_name:
                bonus += 0.08
            scored_ru.append((round(cand.combined_score + bonus, 4), cand))
        scored_ru.sort(key=lambda it: (-it[0], it[1].asset_id))
        return [
            PrintCurateRunnerUp(
                asset_id=c.asset_id,
                score=sc,
                rationale=_build_shot_rationale(c, prompt_tokens=prompt_tokens),
            )
            for sc, c in scored_ru[:MAX_RUNNER_UPS]
        ]

    idx = 0
    spread_idx = 1
    prev_month: int | None = None
    while idx < len(selected_interior) and spread_idx < target_spreads:
        rem_photos = len(selected_interior) - idx
        rem_spreads = target_spreads - spread_idx
        cur = selected_interior[idx]

        # Choose spread template based on story rhythm & orientation geometry
        is_chapter_break = (
            prev_month is not None
            and cur.captured_month != prev_month
            and rem_spreads >= 3
            and (spread_idx % 4 == 1)
        )

        if is_chapter_break:
            tpl = "chapter_opener"
            take = 1
            slot_orients: list[Literal["landscape", "portrait", "square", "any"]] = ["portrait"]
        elif rem_photos >= 4 and rem_photos > rem_spreads + 2 and (spread_idx % 4 == 3):
            tpl = "4up_grid"
            take = 4
            slot_orients = ["square", "square", "square", "square"]
        elif rem_photos >= 2 and (rem_photos > rem_spreads or cur.orientation == "portrait"):
            tpl = "2up_asymmetric"
            take = 2
            slot_orients = ["landscape", "portrait"]
        else:
            tpl = "1up_full_bleed"
            take = 1
            slot_orients = ["landscape"]

        group = selected_interior[idx : idx + take]
        # For 2up_asymmetric, place landscape/wider frame in the dominant left slot (0), portrait on right (1)
        if tpl == "2up_asymmetric" and len(group) == 2 and group[1].aspect_ratio > group[0].aspect_ratio:
            group = [group[1], group[0]]

        lead = group[0]
        spread_title = (
            f"{_MONTH_NAMES[lead.captured_month]} {lead.captured_year} — "
            f"{_short_title_for_photo(lead, fallback=f'Chapter {spread_idx}')}"
        )[:120]

        for slot_i, cand in enumerate(group):
            pref_o = slot_orients[slot_i] if slot_i < len(slot_orients) else "any"
            role = {
                "chapter_opener": "Chapter opener anchor",
                "1up_full_bleed": "Full-bleed hero spread",
                "2up_asymmetric": "Primary asymmetric frame" if slot_i == 0 else "Complementary split frame",
                "4up_grid": f"Story grid frame {slot_i + 1}/4",
            }.get(tpl, "Story spread frame")
            picks.append(
                PrintCuratePick(
                    slot_key=f"spread_{spread_idx}_slot_{slot_i}",
                    month=cand.captured_month,
                    year=cand.captured_year,
                    spread_index=spread_idx,
                    template=tpl,
                    title=spread_title if slot_i == 0 else "",
                    caption=_short_caption_for_photo(cand),
                    asset_id=cand.asset_id,
                    rationale=_build_shot_rationale(
                        cand, prompt_tokens=prompt_tokens, role_note=role
                    ),
                    score=round(cand.combined_score + _orientation_fit_bonus(cand, pref_o), 4),
                    runner_ups=_pick_runners_for_slot(cand, pref_o),
                )
            )

        prev_month = lead.captured_month
        idx += take
        spread_idx += 1

    years = sorted({c.captured_year for c in selected_interior} | {cover_cand.captured_year})
    year_span = str(years[0]) if len(years) == 1 else f"{years[0]}–{years[-1]}"
    title_suggestion = (
        book_title
        if book_title and book_title.lower() not in ("untitled", "new book", "my photo book")
        else (
            f"{req.prompt.strip().title()[:48]} ({year_span})"
            if req.prompt.strip()
            else f"Story Highlights ({year_span})"
        )
    )
    narrative_summary = (
        f"Sequenced {len(picks)} photographs across {spread_idx} balanced spreads ({year_span}) "
        f"from {len(candidates)} quality-filtered candidates."
    )
    return title_suggestion[:120], narrative_summary, picks


# ============================================================================
# Cloud AI Director Mode (Up to 250 Pre-Filtered Candidates + Pseudonymization)
# ============================================================================


def _resolve_cloud_director_transport(
    db: Database,
    config: BootstrapConfig,
    *,
    injected_transport: CloudTransport | None = None,
    use_keyring: bool = True,
) -> tuple[CloudTransport, str, str]:
    """Validate offline mode & resolve (transport, provider, model_id) for Cloud AI Director."""
    with db.read_conn() as rconn:
        if is_offline_mode(rconn):
            raise PrintCuratorOfflineError(
                "Global Offline Mode is enabled; Cloud AI Director is blocked."
            )
        provider = get_task_cloud_provider(rconn, "reasoning")
        if provider == "openai_compat":
            model_id = resolve_openai_compat_reasoning_model(rconn)
            base_url = (
                get_setting(rconn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL)
                or DEFAULT_OPENAI_COMPAT_BASE_URL
            ).strip()
        elif provider == "anthropic":
            model_id = resolve_anthropic_reasoning_model(rconn)
            base_url = None
        else:
            model_id = (
                get_setting(rconn, "cloud_model_book_curate")
                or get_setting(rconn, "cloud_model_reasoning")
                or "gemini-4-neon"
            ).strip()
            base_url = None

    if injected_transport is not None:
        return injected_transport, provider, model_id

    secret_name = secret_name_for_provider(provider)
    api_key = get_secret(secret_name, data_dir=config.data_dir, use_keyring=use_keyring)
    if not api_key:
        label = provider_display_name(provider)
        raise PrintCuratorConfigError(
            f"{label} API key is not configured in Settings -> Cloud AI."
        )
    transport = build_cloud_transport(provider, api_key, base_url=base_url)
    return transport, provider, model_id


def _build_cloud_candidate_payload(candidates: list[CandidatePhoto]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for c in candidates[:MAX_PRINT_CURATOR_CANDIDATES]:
        item: dict[str, Any] = {
            "asset_id": c.asset_id,
            "date": c.date_key,
            "month": c.captured_month,
            "orientation": c.orientation,
            "resolution": f"{c.width}x{c.height}",
            "rating": c.rating,
            "quality_score": round(c.quality_score, 3),
        }
        if c.relevance_score > 0:
            item["prompt_relevance"] = round(c.relevance_score, 3)
        if c.location_text:
            item["location"] = c.location_text[:80]
        if c.scene_summary:
            item["summary"] = c.scene_summary[:140]
        if c.user_caption:
            item["caption"] = c.user_caption[:100]
        if c.tags:
            item["tags"] = c.tags[:8]
        if c.moods:
            item["mood"] = c.moods[:4]
        if c.people:
            item["people"] = c.people[:6]
        payload.append(item)
    return payload


def _curate_with_cloud_director(
    db: Database,
    config: BootstrapConfig,
    *,
    mode: Literal["book", "calendar"],
    project_title: str,
    candidates: list[CandidatePhoto],
    local_title: str,
    local_summary: str,
    local_picks: list[PrintCuratePick],
    req: PrintCurateRequest,
    calendar_proj: calendars_q.CalendarProjectOut | None = None,
    cloud_transport: CloudTransport | None = None,
    use_keyring: bool = True,
) -> tuple[Literal["local", "cloud"], str, str, str, list[PrintCuratePick]]:
    transport, _provider, model_id = _resolve_cloud_director_transport(
        db,
        config,
        injected_transport=cloud_transport,
        use_keyring=use_keyring,
    )

    cand_by_id = {c.asset_id: c for c in candidates}
    local_by_slot = {p.slot_key: p for p in local_picks}

    forward_map: dict[str, str] = {}
    reverse_map: dict[str, str] = {}
    if req.pseudonymize_people:
        primary_names: list[str] = []
        for c in candidates:
            primary_names.extend(c.people)
        with db.read_conn() as rconn:
            all_names = [
                str(r["display_name"]).strip()
                for r in rconn.execute(
                    "SELECT display_name FROM people WHERE display_name IS NOT NULL AND TRIM(display_name) != ''"
                ).fetchall()
            ]
        forward_map, reverse_map = build_pseudonym_maps(primary_names, all_names)

    candidate_payload = _build_cloud_candidate_payload(candidates)
    if mode == "calendar" and calendar_proj is not None:
        month_pairs = calendars_q.iter_calendar_months(calendar_proj.year, calendar_proj.start_month)
        slot_spec = ", ".join(
            ["cover"] + [f"month_{mo} ({_MONTH_NAMES[mo]} {yr})" for yr, mo in month_pairs]
        )
        prompt_lines = [
            f"You are an editorial Print Studio Director curating a 12-month printable photo calendar ({calendar_proj.format_preset}).",
            "Use ONLY asset_ids present in the candidate pool. Never repeat an asset_id across slots.",
            f"Required slots: {slot_spec}.",
            "Match each month to its capture month and season when available, preferring strong landscape/print-ready shots.",
            "Return JSON with title_suggestion, narrative_summary, and picks (slot_key, month, year, title, caption, asset_id, rationale).",
        ]
        schema = _CLOUD_CALENDAR_CURATOR_SCHEMA
    else:
        prompt_lines = [
            f"You are an editorial Print Studio Director curating a {req.target_spreads}-spread printed photo book.",
            "Use ONLY asset_ids present in the candidate pool. Never repeat an asset_id across slots.",
            "Available templates: cover (1 slot), chapter_opener (1 slot), 1up_full_bleed (1 slot), 2up_asymmetric (2 slots), 4up_grid (4 slots).",
            "Start with spread_index 0 (template='cover', slot_key='cover'), then interior story spreads with vivid titles, captions, and 'Why this shot?' rationales.",
            "Return JSON with title_suggestion, narrative_summary, and picks.",
        ]
        schema = _CLOUD_BOOK_CURATOR_SCHEMA

    if project_title:
        prompt_lines.append(f"Project title: {project_title}")
    if req.prompt.strip():
        prompt_lines.append(f"User direction: {req.prompt.strip()}")
    if req.pseudonymize_people and forward_map:
        prompt_lines.append(
            "People are anonymized as Person_A, Person_B, etc. Refer to them ONLY using those exact Person_X tokens."
        )
    prompt_lines.append(
        f"Pre-filtered candidate photos ({len(candidate_payload)}): "
        f"{json.dumps(candidate_payload, ensure_ascii=False)}"
    )
    prompt_text = "\n".join(prompt_lines)
    if req.pseudonymize_people and forward_map:
        prompt_text = apply_text_replacements(prompt_text, forward_map)

    try:
        resp = transport.generate_json(model_id, prompt_text, [], schema)
        data = resp.data if isinstance(resp.data, dict) else {}
    except Exception as exc:
        logger.warning("Cloud AI Director failed (%s); falling back to Local Smarts", exc)
        return "local", f"local-fallback ({model_id})", local_title, local_summary, local_picks

    raw_picks = data.get("picks")
    if not isinstance(raw_picks, list) or not raw_picks:
        return "local", f"local-fallback ({model_id})", local_title, local_summary, local_picks

    def _unmap(s: Any) -> str:
        text = str(s or "").strip()
        if req.pseudonymize_people and reverse_map and text:
            return apply_text_replacements(text, reverse_map)
        return text

    valid_picks: list[PrintCuratePick] = []
    seen_assets: set[int] = set()
    seen_slots: set[str] = set()

    for idx, rp in enumerate(raw_picks):
        if not isinstance(rp, dict):
            continue
        try:
            aid = int(rp["asset_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if aid not in cand_by_id or aid in seen_assets:
            continue

        slot_key = str(rp.get("slot_key") or "").strip()
        if not slot_key:
            slot_key = "cover" if idx == 0 else (f"month_{idx}" if mode == "calendar" else f"spread_{idx}_slot_0")
        if slot_key in seen_slots:
            continue

        cand = cand_by_id[aid]
        local_ref = local_by_slot.get(slot_key)
        seen_assets.add(aid)
        seen_slots.add(slot_key)

        month_val = rp.get("month")
        if month_val is None and slot_key.startswith("month_"):
            with contextlib.suppress(ValueError):
                month_val = int(slot_key.split("_", 1)[1])
        year_val = rp.get("year")
        if year_val is None and local_ref is not None:
            year_val = local_ref.year

        spread_idx_val = rp.get("spread_index")
        tpl_val = str(rp.get("template") or "").strip() or None
        if mode == "book":
            if spread_idx_val is None:
                spread_idx_val = 0 if slot_key == "cover" else (
                    local_ref.spread_index if local_ref is not None else len(valid_picks)
                )
            if tpl_val is None:
                tpl_val = "cover" if int(spread_idx_val) == 0 else (
                    local_ref.template if local_ref is not None else "1up_full_bleed"
                )

        # Attach up to 4 runner-ups from local reference or remaining pool
        runners: list[PrintCurateRunnerUp] = []
        if local_ref is not None:
            runners = [r for r in local_ref.runner_ups if r.asset_id != aid][:MAX_RUNNER_UPS]
        if len(runners) < MAX_RUNNER_UPS:
            existing_ru = {r.asset_id for r in runners} | {aid}
            for c_alt in candidates:
                if c_alt.asset_id in existing_ru:
                    continue
                runners.append(
                    PrintCurateRunnerUp(
                        asset_id=c_alt.asset_id,
                        score=round(c_alt.combined_score, 4),
                        rationale=_build_shot_rationale(c_alt, target_month=month_val),
                    )
                )
                existing_ru.add(c_alt.asset_id)
                if len(runners) >= MAX_RUNNER_UPS:
                    break

        valid_picks.append(
            PrintCuratePick(
                slot_key=slot_key,
                month=int(month_val) if month_val is not None else None,
                year=int(year_val) if year_val is not None else None,
                spread_index=int(spread_idx_val) if spread_idx_val is not None else None,
                template=tpl_val,
                title=_unmap(rp.get("title"))[:120] or (local_ref.title if local_ref else ""),
                caption=_unmap(rp.get("caption"))[:240] or _short_caption_for_photo(cand),
                asset_id=aid,
                rationale=_unmap(rp.get("rationale"))[:300] or _build_shot_rationale(cand),
                score=round(cand.combined_score, 4),
                runner_ups=runners,
            )
        )

    if not valid_picks:
        return "local", f"local-fallback ({model_id})", local_title, local_summary, local_picks

    # Fill any missing calendar months cleanly from Local Smarts picks so a calendar is always complete
    if mode == "calendar":
        for lp in local_picks:
            if lp.slot_key not in seen_slots:
                fallback_aid = lp.asset_id
                if fallback_aid in seen_assets:
                    alt = next((r.asset_id for r in lp.runner_ups if r.asset_id not in seen_assets), None)
                    if alt is not None:
                        fallback_aid = alt
                seen_slots.add(lp.slot_key)
                seen_assets.add(fallback_aid)
                valid_picks.append(lp.model_copy(update={"asset_id": fallback_aid}))

        # Sort calendar picks: cover first, then project month order
        slot_order = {lp.slot_key: i for i, lp in enumerate(local_picks)}
        valid_picks.sort(key=lambda p: slot_order.get(p.slot_key, 999))

    title_out = _unmap(data.get("title_suggestion"))[:120] or local_title
    summary_out = _unmap(data.get("narrative_summary"))[:400] or local_summary
    return "cloud", model_id, title_out, summary_out, valid_picks


# ============================================================================
# Override & Persistence Helpers
# ============================================================================


def _apply_override_picks(
    picks: list[PrintCuratePick],
    overrides: list[dict[str, Any]] | None,
    selected_overrides: dict[str, int] | None = None,
) -> list[PrintCuratePick]:
    ov_by_slot: dict[str, dict[str, Any]] = {}
    if selected_overrides:
        for slot_key, aid in selected_overrides.items():
            if slot_key and aid is not None:
                ov_by_slot[str(slot_key)] = {"slot_key": str(slot_key), "asset_id": int(aid)}
    if overrides:
        for ov in overrides:
            if isinstance(ov, dict) and ov.get("slot_key"):
                ov_by_slot[str(ov["slot_key"])] = ov
    if not ov_by_slot:
        return picks

    updated: list[PrintCuratePick] = []
    for p in picks:
        ov = ov_by_slot.get(p.slot_key)
        if ov is None:
            updated.append(p)
            continue
        patch: dict[str, Any] = {}
        if ov.get("asset_id") is not None:
            with contextlib.suppress(TypeError, ValueError):
                patch["asset_id"] = int(ov["asset_id"])
        if ov.get("title") is not None:
            patch["title"] = str(ov["title"])[:120]
        if ov.get("caption") is not None:
            patch["caption"] = str(ov["caption"])[:240]
        if ov.get("rationale") is not None:
            patch["rationale"] = str(ov["rationale"])[:300]
        updated.append(p.model_copy(update=patch))
    return updated


def _persist_book_picks(
    conn: sqlite3.Connection,
    book_id: int,
    *,
    narrative_summary: str,
    picks: list[PrintCuratePick],
) -> None:
    grouped: dict[int, dict[str, Any]] = {}
    for p in picks:
        sp_idx = int(p.spread_index) if p.spread_index is not None else (0 if p.slot_key == "cover" else 1)
        entry = grouped.get(sp_idx)
        if entry is None:
            tpl = p.template or ("cover" if sp_idx == 0 else "1up_full_bleed")
            entry = {
                "template": tpl,
                "chapter_title": p.title or None,
                "caption": p.caption or None,
                "slots": [],
            }
            grouped[sp_idx] = entry
        slot_idx = len(entry["slots"])
        entry["slots"].append(
            {
                "slot_index": slot_idx,
                "asset_id": p.asset_id,
                "caption": p.caption or None,
            }
        )

    ordered_specs = [grouped[k] for k in sorted(grouped.keys())]
    books_q.replace_book_spreads_from_curation(
        conn,
        book_id,
        narrative_arc_summary=narrative_summary or None,
        spreads_spec=ordered_specs,
    )


def _persist_calendar_picks(
    conn: sqlite3.Connection,
    calendar_id: int,
    picks: list[PrintCuratePick],
) -> None:
    cover_aid: int | None = None
    cover_meta: dict[str, Any] = {}
    month_specs: list[dict[str, Any]] = []
    for p in picks:
        if p.slot_key == "cover" or p.month is None:
            cover_aid = p.asset_id
            cover_meta = {
                "title": p.title or None,
                "caption": p.caption or None,
                "rationale": p.rationale or None,
                "runner_ups": [ru.model_dump() for ru in p.runner_ups[:MAX_RUNNER_UPS]],
            }
        else:
            month_specs.append(
                {
                    "month": int(p.month),
                    "year": int(p.year) if p.year is not None else None,
                    "asset_id": p.asset_id,
                    "title": p.title or None,
                    "caption": p.caption or None,
                    "rationale": p.rationale or None,
                    "runner_ups": [ru.model_dump() for ru in p.runner_ups[:MAX_RUNNER_UPS]],
                }
            )
    calendars_q.apply_curated_picks_to_calendar(
        conn,
        calendar_id,
        cover_asset_id=cover_aid,
        month_picks=month_specs,
        cover_meta=cover_meta,
    )


# ============================================================================
# Public Entrypoints
# ============================================================================


def curate_calendar(
    db: Database,
    config: BootstrapConfig,
    calendar_id: int,
    req: PrintCurateRequest,
    *,
    cloud_transport: CloudTransport | None = None,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
    probe_llama: bool = False,
    use_keyring: bool = True,
) -> PrintCurateResponse:
    """Curate Cover + 12 seasonal monthly frames for a Printable Photo Calendar (Local or Cloud)."""
    with db.read_conn() as rconn:
        cal = calendars_q.get_calendar(rconn, calendar_id)
        if cal is None:
            raise ValueError(f"Calendar {calendar_id} not found")
        if req.engine == "cloud" and is_offline_mode(rconn):
            raise PrintCuratorOfflineError(
                "Global Offline Mode is enabled; Cloud AI Director is blocked."
            )
        candidates = _load_filtered_candidates(
            rconn,
            req,
            query_embedder=query_embedder,
            visual_query_embedder=visual_query_embedder,
            max_candidates=MAX_PRINT_CURATOR_CANDIDATES,
        )

    if not candidates:
        return PrintCurateResponse(
            engine_used=req.engine,
            model_name="local-smarts-v5",
            candidate_count=0,
            applied=False,
            title_suggestion=cal.title,
            narrative_summary="No eligible photos matched the selected curation filters.",
            picks=[],
        )

    local_title, local_summary, local_picks = _curate_calendar_local(
        candidates, calendar_proj=cal, req=req
    )

    if req.engine == "cloud":
        engine_used, model_name, title_sugg, summary, picks = _curate_with_cloud_director(
            db,
            config,
            mode="calendar",
            project_title=cal.title,
            candidates=candidates,
            local_title=local_title,
            local_summary=local_summary,
            local_picks=local_picks,
            req=req,
            calendar_proj=cal,
            cloud_transport=cloud_transport,
            use_keyring=use_keyring,
        )
    else:
        cand_by_id = {c.asset_id: c for c in candidates}
        title_sugg, summary, model_name = _maybe_polish_with_local_llm(
            db,
            mode="calendar",
            prompt=req.prompt,
            title_suggestion=local_title,
            narrative_summary=local_summary,
            picks=local_picks,
            cand_by_id=cand_by_id,
            probe_llama=probe_llama,
        )
        engine_used = "local"
        picks = local_picks

    picks = _apply_override_picks(picks, req.override_picks, req.selected_overrides)

    applied = False
    if req.apply and picks:
        with db.write_tx() as wconn:
            _persist_calendar_picks(wconn, calendar_id, picks)
        applied = True

    return PrintCurateResponse(
        engine_used=engine_used,
        model_name=model_name,
        candidate_count=len(candidates),
        applied=applied,
        title_suggestion=title_sugg,
        narrative_summary=summary,
        picks=picks,
    )


def curate_photo_book(
    db: Database,
    config: BootstrapConfig,
    book_id: int,
    req: PrintCurateRequest,
    *,
    cloud_transport: CloudTransport | None = None,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
    probe_llama: bool = False,
    use_keyring: bool = True,
) -> PrintCurateResponse:
    """Curate balanced multi-spread Photo Book layouts with rationales & runner-ups (Local or Cloud)."""
    with db.read_conn() as rconn:
        book = books_q.get_photo_book_detail(rconn, book_id)
        if book is None:
            raise ValueError(f"Photo book {book_id} not found")
        if req.engine == "cloud" and is_offline_mode(rconn):
            raise PrintCuratorOfflineError(
                "Global Offline Mode is enabled; Cloud AI Director is blocked."
            )

        effective_req = req
        if (
            req.collection_id is None
            and req.folder_path is None
            and req.library_id is None
            and req.year is None
            and not req.person_ids
            and not req.prompt.strip()
            and book.source_collection_id is not None
        ):
            effective_req = req.model_copy(update={"collection_id": book.source_collection_id})

        candidates = _load_filtered_candidates(
            rconn,
            effective_req,
            query_embedder=query_embedder,
            visual_query_embedder=visual_query_embedder,
            max_candidates=MAX_PRINT_CURATOR_CANDIDATES,
        )

    if not candidates:
        return PrintCurateResponse(
            engine_used=req.engine,
            model_name="local-smarts-v5",
            candidate_count=0,
            applied=False,
            title_suggestion=book.title,
            narrative_summary="No eligible photos matched the selected curation filters.",
            picks=[],
        )

    local_title, local_summary, local_picks = _curate_book_local(
        candidates, book_title=book.title, req=effective_req
    )

    if req.engine == "cloud":
        engine_used, model_name, title_sugg, summary, picks = _curate_with_cloud_director(
            db,
            config,
            mode="book",
            project_title=book.title,
            candidates=candidates,
            local_title=local_title,
            local_summary=local_summary,
            local_picks=local_picks,
            req=effective_req,
            cloud_transport=cloud_transport,
            use_keyring=use_keyring,
        )
    else:
        cand_by_id = {c.asset_id: c for c in candidates}
        title_sugg, summary, model_name = _maybe_polish_with_local_llm(
            db,
            mode="book",
            prompt=effective_req.prompt,
            title_suggestion=local_title,
            narrative_summary=local_summary,
            picks=local_picks,
            cand_by_id=cand_by_id,
            probe_llama=probe_llama,
        )
        engine_used = "local"
        picks = local_picks

    picks = _apply_override_picks(picks, req.override_picks, req.selected_overrides)

    applied = False
    if req.apply and picks:
        with db.write_tx() as wconn:
            _persist_book_picks(
                wconn,
                book_id,
                narrative_summary=summary,
                picks=picks,
            )
        applied = True

    return PrintCurateResponse(
        engine_used=engine_used,
        model_name=model_name,
        candidate_count=len(candidates),
        applied=applied,
        title_suggestion=title_sugg,
        narrative_summary=summary,
        picks=picks,
    )
