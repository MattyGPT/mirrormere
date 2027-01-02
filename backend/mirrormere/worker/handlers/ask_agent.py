"""'Ask Mirrormere' conversational curation agent: bounded read-only/draft-only tools, local-first + cloud guardrail."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import row_to_summary
from mirrormere.db.queries.collections import (
    get_collection_assets,
    validate_smart_query,
)
from mirrormere.db.queries.edits_cloud import (
    _TEXT_MODEL_PRICING_PER_M,
    DEFAULT_OPENAI_COMPAT_BASE_URL,
    CloudGuardrailError,
    compute_cloud_text_cost_usd,
    get_task_cloud_provider,
    mark_approval_consumed,
    normalize_cloud_provider,
    provider_display_name,
    record_ai_usage,
    resolve_anthropic_reasoning_model,
    resolve_openai_compat_reasoning_model,
    secret_name_for_provider,
    validate_cloud_approval,
)
from mirrormere.db.queries.search import hybrid_search
from mirrormere.db.queries.settings import get_setting
from mirrormere.db.queries.video_intel import find_transcript_match_timestamp
from mirrormere.db.queries.visual_search import find_visually_similar
from mirrormere.models import (
    AskProposedBook,
    AskProposedCollection,
    AskRequest,
    AskResponse,
    AssetSummary,
    CloudLedgerStatus,
    SmartQueryAst,
    SmartRule,
)
from mirrormere.secrets import (
    get_secret,
)
from mirrormere.worker.handlers.cloud_gemini import (
    CloudTransport,
    build_cloud_transport,
)
from mirrormere.worker.handlers.vlm_local import (
    DEFAULT_LLAMA_BASE_URL,
    _read_setting_with_aliases,
    probe_llama_server,
)

logger = logging.getLogger(__name__)

DEFAULT_CLOUD_ASK_MODEL = "gemini-4-neon"
LOCAL_PROBE_TIMEOUT_S = 1.5
LOCAL_CHAT_TIMEOUT_S = 10.0

ALLOWED_ASK_TOOLS: frozenset[str] = frozenset(
    {
        "search_assets",
        "find_similar",
        "get_person_stats",
        "list_trips",
        "search_ocr_and_transcripts",
        "draft_smart_collection",
        "draft_photo_book",
    }
)

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_BOOK_COUNT_RE = re.compile(r"\b(\d{1,2})\s*[- ]?\s*(?:photo|photos|image|images|pic|pics|page|pages)\b", re.IGNORECASE)
_SIMILAR_ID_RE = re.compile(r"(?:similar\s+to|like)\s+(?:photo|asset|image|#)?\s*#?(\d+)\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-zA-Z0-9']+")

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "as", "the", "of", "in", "on", "at", "to", "for", "from", "with", "without",
        "and", "or", "but", "is", "are", "was", "were", "be", "been", "being", "my", "our",
        "me", "us", "you", "your", "this", "that", "these", "those", "them", "it", "all",
        "any", "some", "also", "then", "by", "via", "using", "excluding", "exclude",
        "find", "show", "get", "list", "give", "search", "look", "looking", "please", "can",
        "could", "would", "make", "create", "build", "draft", "put", "save", "turn", "into",
        "photos", "photo", "pictures", "picture", "pics", "pic", "images", "image", "shots",
        "shot", "clips", "clip", "assets", "media", "best", "top",
        "sharpest", "sharp", "crisp", "focus", "clear", "no", "not", "blink", "blinks",
        "blinking", "eyes", "open", "closed", "smart", "collection", "album", "book",
        "photobook", "highlight", "highlights", "trip", "trips", "last", "recent", "latest",
        "vacation", "how", "many", "count", "stats", "statistics", "about", "where", "when",
        "who", "what", "which", "said", "spoke", "spoken", "talking", "transcript", "mention",
        "mentioned",
        "text", "only", "just", "most", "good", "great", "nice",
    }
)

_ASSET_HYDRATE_SELECT = """
    a.id,
    a.library_id,
    a.rel_path,
    a.filename,
    a.media_type,
    a.width,
    a.height,
    a.aspect_ratio,
    a.captured_at_utc,
    a.captured_tz_offset_min,
    a.rating,
    a.flag,
    a.duration_ms,
    a.burst_group_id,
    COALESCE(bg.frame_count, 1) AS burst_count,
    a.sharpness_score,
    a.file_size,
    a.aesthetic_score,
    a.is_clutter_candidate,
    a.video_sprite_rel_path,
    a.video_sprite_meta_json,
    l.city_name,
    l.admin1_name,
    l.country_name,
    l.display_path,
    v.scene_summary,
    v.dominant_colors_json,
    EXISTS (
        SELECT 1 FROM face_detections fd_b
        WHERE fd_b.asset_id = a.id AND fd_b.is_blinking = 1
    ) AS has_blinking_face,
    EXISTS (
        SELECT 1 FROM asset_pairs ap
        WHERE ap.primary_asset_id = a.id
          AND ap.pair_type = 'live_photo'
          AND ap.status = 'active'
    ) AS has_live_photo,
    (
        EXISTS (
            SELECT 1 FROM asset_pairs ap
            WHERE ap.primary_asset_id = a.id
              AND ap.pair_type = 'raw_jpeg'
              AND ap.status = 'active'
        )
        OR EXISTS (
            SELECT 1 FROM asset_pairs ap
            WHERE ap.secondary_asset_id = a.id
              AND ap.pair_type = 'raw_jpeg'
              AND ap.status = 'active'
        )
    ) AS has_raw_pair
"""

_ASSET_HYDRATE_JOINS = """
    LEFT JOIN burst_groups bg ON bg.id = a.burst_group_id
    LEFT JOIN asset_locations l ON l.asset_id = a.id
    LEFT JOIN vlm_annotations v ON v.asset_id = a.id AND v.is_active = 1
"""


@dataclass(slots=True)
class _CatalogVocab:
    people: list[tuple[int, str]] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    trips: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class _AgentState:
    cited_by_id: dict[int, AssetSummary] = field(default_factory=dict)
    cited_order: list[int] = field(default_factory=list)
    tool_calls_summary: list[str] = field(default_factory=list)
    person_stats: list[dict[str, Any]] = field(default_factory=list)
    trips: list[dict[str, Any]] = field(default_factory=list)
    proposed_collection: AskProposedCollection | None = None
    proposed_book: AskProposedBook | None = None
    notes: list[str] = field(default_factory=list)

    def add_assets(self, assets: list[AssetSummary]) -> None:
        for asset in assets:
            aid = int(asset.id)
            if aid not in self.cited_by_id:
                self.cited_order.append(aid)
                self.cited_by_id[aid] = asset
            elif (
                asset.matched_timestamp_sec is not None
                and self.cited_by_id[aid].matched_timestamp_sec is None
            ):
                self.cited_by_id[aid] = asset

    def ordered_assets(self, limit: int = 24) -> list[AssetSummary]:
        return [self.cited_by_id[aid] for aid in self.cited_order[:limit] if aid in self.cited_by_id]


def _load_catalog_vocab(conn: sqlite3.Connection) -> _CatalogVocab:
    people_rows = conn.execute(
        """
        SELECT id, display_name
        FROM people
        WHERE merged_into_person_id IS NULL
        ORDER BY length(display_name) DESC, id ASC
        LIMIT 200
        """
    ).fetchall()
    people = [(int(r["id"]), str(r["display_name"]).strip()) for r in people_rows if r["display_name"]]

    country_rows = conn.execute(
        """
        SELECT DISTINCT country_name
        FROM asset_locations
        WHERE country_name IS NOT NULL AND TRIM(country_name) != ''
        ORDER BY length(country_name) DESC
        LIMIT 150
        """
    ).fetchall()
    countries = [str(r["country_name"]).strip() for r in country_rows]

    city_rows = conn.execute(
        """
        SELECT DISTINCT city_name
        FROM asset_locations
        WHERE city_name IS NOT NULL AND TRIM(city_name) != ''
        ORDER BY length(city_name) DESC
        LIMIT 200
        """
    ).fetchall()
    cities = [str(r["city_name"]).strip() for r in city_rows]

    year_rows = conn.execute(
        """
        SELECT DISTINCT captured_year
        FROM assets
        WHERE status = 'active' AND captured_year IS NOT NULL
        ORDER BY captured_year DESC
        LIMIT 80
        """
    ).fetchall()
    years = [int(r["captured_year"]) for r in year_rows]

    trip_rows = conn.execute(
        """
        SELECT id, title, date_start_utc, date_end_utc, primary_location_text
        FROM collections
        WHERE collection_type = 'trip'
        ORDER BY COALESCE(date_start_utc, updated_at) DESC, id DESC
        LIMIT 25
        """
    ).fetchall()
    trips = [
        {
            "id": int(r["id"]),
            "name": str(r["title"]),
            "start_utc": r["date_start_utc"],
            "end_utc": r["date_end_utc"],
            "location_label": r["primary_location_text"],
        }
        for r in trip_rows
    ]

    return _CatalogVocab(
        people=people,
        countries=countries,
        cities=cities,
        years=years,
        trips=trips,
    )


def _hydrate_assets_by_ids(
    conn: sqlite3.Connection,
    asset_ids: list[int],
    *,
    matched_timestamps: dict[int, float] | None = None,
) -> list[AssetSummary]:
    unique_ids = list(dict.fromkeys(int(x) for x in asset_ids if x is not None))
    if not unique_ids:
        return []
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"""
        SELECT {_ASSET_HYDRATE_SELECT}
        FROM assets a
        {_ASSET_HYDRATE_JOINS}
        WHERE a.id IN ({placeholders}) AND a.status = 'active'
        """,
        unique_ids,
    ).fetchall()
    by_id: dict[int, AssetSummary] = {}
    ts_map = matched_timestamps or {}
    for row in rows:
        summary = row_to_summary(row)
        if summary.id in ts_map:
            summary = summary.model_copy(update={"matched_timestamp_sec": float(ts_map[summary.id])})
        by_id[summary.id] = summary
    return [by_id[aid] for aid in unique_ids if aid in by_id]


# ---------------------------------------------------------------------------
# Bounded Read-Only + Draft-Only Tool Implementations
# ---------------------------------------------------------------------------


def _tool_search_assets(
    conn: sqlite3.Connection,
    state: _AgentState,
    *,
    q: str | None = None,
    person_ids: list[int] | None = None,
    country: str | None = None,
    city: str | None = None,
    year_min: int | None = None,
    year_max: int | None = None,
    media_type: str | None = None,
    min_rating: int | None = None,
    flag: str | None = None,
    quality_sharpness: str | None = None,
    min_aesthetic: float | None = None,
    exclude_blinks: bool = False,
    exclude_clutter: bool = False,
    sort_by: str | None = None,
    limit: int = 20,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
) -> list[AssetSummary]:
    clamped_limit = max(1, min(int(limit), 48))

    q_vec: bytes | None = None
    vis_vec: bytes | None = None
    clean_q = (q or "").strip() or None
    if clean_q:
        if query_embedder is not None:
            try:
                raw_q = query_embedder(clean_q)
                q_vec = bytes(raw_q) if isinstance(raw_q, (bytes, bytearray, memoryview)) else None
            except Exception as exc:
                logger.debug("Ask text query_embedder skipped: %s", exc)
        if visual_query_embedder is not None:
            try:
                raw_v = visual_query_embedder(clean_q)
                vis_vec = bytes(raw_v) if isinstance(raw_v, (bytes, bytearray, memoryview)) else None
            except Exception as exc:
                logger.debug("Ask visual_query_embedder skipped: %s", exc)

    res = hybrid_search(
        conn,
        q=clean_q,
        query_vector=q_vec,
        visual_query_vector=vis_vec,
        year_min=year_min,
        year_max=year_max,
        country=country,
        city=city,
        min_rating=min_rating,
        flag=flag,
        media_type=media_type,
        quality_sharpness=quality_sharpness,
        person_ids=person_ids,
        min_aesthetic=min_aesthetic,
        exclude_blinks=exclude_blinks,
        exclude_clutter=exclude_clutter,
        limit=max(clamped_limit, 24),
    )

    items: list[AssetSummary] = [
        AssetSummary.model_validate(item.model_dump(include=set(AssetSummary.model_fields.keys())))
        for item in res.items
    ]

    # Relax VLM-only sharpness filter if catalog hasn't been VLM-tagged yet
    if not items and quality_sharpness is not None:
        res_relaxed = hybrid_search(
            conn,
            q=clean_q,
            query_vector=q_vec,
            visual_query_vector=vis_vec,
            year_min=year_min,
            year_max=year_max,
            country=country,
            city=city,
            min_rating=min_rating,
            flag=flag,
            media_type=media_type,
            person_ids=person_ids,
            min_aesthetic=min_aesthetic,
            exclude_blinks=exclude_blinks,
            exclude_clutter=exclude_clutter,
            limit=max(clamped_limit, 24),
        )
        items = [
            AssetSummary.model_validate(
                item.model_dump(include=set(AssetSummary.model_fields.keys()))
            )
            for item in res_relaxed.items
        ]

    # If residual conversational keywords zeroed out exact structured filters, retry with q=None
    has_structured_filter = bool(
        person_ids
        or country
        or city
        or year_min is not None
        or year_max is not None
        or media_type
    )
    if not items and clean_q and has_structured_filter:
        res_struct = hybrid_search(
            conn,
            q=None,
            year_min=year_min,
            year_max=year_max,
            country=country,
            city=city,
            min_rating=min_rating,
            flag=flag,
            media_type=media_type,
            person_ids=person_ids,
            min_aesthetic=min_aesthetic,
            exclude_blinks=exclude_blinks,
            exclude_clutter=exclude_clutter,
            limit=max(clamped_limit, 24),
        )
        items = [
            AssetSummary.model_validate(
                item.model_dump(include=set(AssetSummary.model_fields.keys()))
            )
            for item in res_struct.items
        ]

    if sort_by == "sharpness":
        items.sort(
            key=lambda a: (
                float(a.sharpness_score or 0.0),
                float(a.aesthetic_score or 0.0),
                a.rating,
            ),
            reverse=True,
        )
    elif sort_by == "aesthetic":
        items.sort(
            key=lambda a: (
                1 if a.flag == "pick" else 0,
                float(a.aesthetic_score or 0.0),
                a.rating,
                float(a.sharpness_score or 0.0),
            ),
            reverse=True,
        )

    trimmed = items[:clamped_limit]
    parts: list[str] = []
    if clean_q:
        parts.append(f"q={clean_q!r}")
    if person_ids:
        parts.append(f"people={person_ids}")
    if country:
        parts.append(f"country={country!r}")
    if city:
        parts.append(f"city={city!r}")
    if year_min or year_max:
        parts.append(f"years={year_min or ''}..{year_max or ''}")
    if media_type:
        parts.append(f"media_type={media_type}")
    if exclude_blinks:
        parts.append("exclude_blinks=true")
    if sort_by:
        parts.append(f"sort={sort_by}")
    state.tool_calls_summary.append(
        f"search_assets({', '.join(parts) or 'all'}) -> {len(trimmed)} assets"
    )
    state.add_assets(trimmed)
    return trimmed


def _tool_find_similar(
    conn: sqlite3.Connection,
    state: _AgentState,
    *,
    asset_id: int,
    limit: int = 12,
) -> list[AssetSummary]:
    res = find_visually_similar(conn, int(asset_id), limit=max(1, min(int(limit), 30)))
    items = [
        AssetSummary.model_validate(item.model_dump(include=set(AssetSummary.model_fields.keys())))
        for item in res.items
    ]
    state.tool_calls_summary.append(f"find_similar(asset_id={asset_id}) -> {len(items)} assets")
    state.add_assets(items)
    return items


def _tool_get_person_stats(
    conn: sqlite3.Connection,
    state: _AgentState,
    *,
    person_name: str | None = None,
) -> list[dict[str, Any]]:
    params: list[Any] = []
    name_filter = ""
    if person_name and person_name.strip():
        name_filter = "AND LOWER(p.display_name) LIKE ?"
        params.append(f"%{person_name.strip().lower()}%")

    rows = conn.execute(
        f"""
        SELECT
            p.id,
            p.display_name,
            COUNT(DISTINCT fd.id) AS face_count,
            COUNT(DISTINCT fd.asset_id) AS asset_count,
            MIN(a.captured_year) AS first_year,
            MAX(a.captured_year) AS last_year
        FROM people p
        LEFT JOIN face_detections fd
          ON fd.person_id = p.id
         AND fd.assignment_state IN ('auto_assigned', 'user_confirmed')
        LEFT JOIN assets a
          ON a.id = fd.asset_id AND a.status = 'active'
        WHERE p.merged_into_person_id IS NULL
          {name_filter}
        GROUP BY p.id, p.display_name
        ORDER BY asset_count DESC, face_count DESC, p.id ASC
        LIMIT 12
        """,
        params,
    ).fetchall()

    stats = [
        {
            "person_id": int(r["id"]),
            "name": str(r["display_name"]),
            "face_count": int(r["face_count"] or 0),
            "asset_count": int(r["asset_count"] or 0),
            "first_year": int(r["first_year"]) if r["first_year"] is not None else None,
            "last_year": int(r["last_year"]) if r["last_year"] is not None else None,
        }
        for r in rows
    ]
    state.person_stats = stats
    state.tool_calls_summary.append(
        f"get_person_stats({person_name or 'all'}) -> {len(stats)} people"
    )
    return stats


def _tool_list_trips(
    conn: sqlite3.Connection,
    state: _AgentState,
    *,
    limit: int = 8,
    include_latest_assets: bool = False,
    trip_filter: str | None = None,
    sort_by: str | None = None,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            c.id,
            c.title,
            c.date_start_utc,
            c.date_end_utc,
            c.primary_location_text,
            COUNT(ca.asset_id) AS asset_count
        FROM collections c
        LEFT JOIN collection_assets ca ON ca.collection_id = c.id
        WHERE c.collection_type = 'trip'
        GROUP BY c.id
        ORDER BY COALESCE(c.date_start_utc, c.updated_at) DESC, c.id DESC
        LIMIT ?
        """,
        (max(1, min(int(limit), 25)),),
    ).fetchall()

    trips = [
        {
            "id": int(r["id"]),
            "name": str(r["title"]),
            "start_utc": r["date_start_utc"],
            "end_utc": r["date_end_utc"],
            "location_label": r["primary_location_text"],
            "asset_count": int(r["asset_count"] or 0),
        }
        for r in rows
    ]
    state.trips = trips
    state.tool_calls_summary.append(f"list_trips() -> {len(trips)} trips")

    if include_latest_assets and trips:
        target = trips[0]
        if trip_filter:
            tf = trip_filter.lower()
            for t in trips:
                if tf in t["name"].lower() or tf in str(t.get("location_label") or "").lower():
                    target = t
                    break
        col_assets = get_collection_assets(conn, target["id"], limit=24)
        if col_assets is not None and col_assets.items:
            items = list(col_assets.items)
            if sort_by == "sharpness":
                items.sort(
                    key=lambda a: (float(a.sharpness_score or 0.0), a.rating),
                    reverse=True,
                )
            elif sort_by == "aesthetic":
                items.sort(
                    key=lambda a: (
                        float(a.aesthetic_score or 0.0),
                        a.rating,
                        float(a.sharpness_score or 0.0),
                    ),
                    reverse=True,
                )
            state.add_assets(items)
            state.notes.append(f"Trip '{target['name']}' ({len(items)} assets)")

    return trips


def _tool_search_ocr_and_transcripts(
    conn: sqlite3.Connection,
    state: _AgentState,
    *,
    query: str | None = None,
    include_clutter_receipts: bool = False,
    limit: int = 20,
) -> list[AssetSummary]:
    clamped_limit = max(1, min(int(limit), 40))
    clean_q = (query or "").strip()
    matched_ids: list[int] = []
    matched_ts: dict[int, float] = {}

    if clean_q:
        like_pat = f"%{clean_q.lower()}%"
        # 1. Transcript hits with timestamps
        tr_rows = conn.execute(
            """
            SELECT vt.asset_id, MIN(vt.start_sec) AS first_ts
            FROM video_transcripts vt
            JOIN assets a ON a.id = vt.asset_id
            WHERE a.status = 'active' AND LOWER(vt.text) LIKE ?
            GROUP BY vt.asset_id
            LIMIT ?
            """,
            (like_pat, clamped_limit),
        ).fetchall()
        for r in tr_rows:
            aid = int(r["asset_id"])
            matched_ids.append(aid)
            matched_ts[aid] = float(r["first_ts"])

        # 2. OCR table hits
        ocr_rows = conn.execute(
            """
            SELECT o.asset_id
            FROM asset_ocr o
            JOIN assets a ON a.id = o.asset_id
            WHERE a.status = 'active' AND LOWER(o.full_text) LIKE ?
            LIMIT ?
            """,
            (like_pat, clamped_limit),
        ).fetchall()
        for r in ocr_rows:
            matched_ids.append(int(r["asset_id"]))

        # 3. FTS5 search across OCR + transcript + filename/caption
        fts_res = hybrid_search(conn, q=clean_q, mode="keyword", limit=clamped_limit)
        for item in fts_res.items:
            matched_ids.append(item.id)
            if item.matched_timestamp_sec is not None and item.id not in matched_ts:
                matched_ts[item.id] = float(item.matched_timestamp_sec)
            elif item.media_type == "video" and item.id not in matched_ts:
                ts = find_transcript_match_timestamp(conn, item.id, clean_q)
                if ts is not None:
                    matched_ts[item.id] = ts

    if include_clutter_receipts or (not matched_ids and not clean_q):
        # Include assets with non-empty OCR text, receipts/screenshots filenames, or clutter candidates
        extra_rows = conn.execute(
            """
            SELECT DISTINCT a.id
            FROM assets a
            LEFT JOIN asset_ocr o ON o.asset_id = a.id
            LEFT JOIN video_transcripts vt ON vt.asset_id = a.id
            WHERE a.status = 'active'
              AND (
                  (o.full_text IS NOT NULL AND TRIM(o.full_text) != '')
                  OR a.is_clutter_candidate = 1
                  OR LOWER(a.filename) LIKE '%receipt%'
                  OR LOWER(a.filename) LIKE '%screenshot%'
                  OR LOWER(a.filename) LIKE '%invoice%'
                  OR vt.id IS NOT NULL
              )
            ORDER BY a.captured_at_utc DESC, a.id DESC
            LIMIT ?
            """,
            (clamped_limit,),
        ).fetchall()
        for r in extra_rows:
            matched_ids.append(int(r["id"]))

    hydrated = _hydrate_assets_by_ids(
        conn, matched_ids[:clamped_limit], matched_timestamps=matched_ts
    )
    state.tool_calls_summary.append(
        f"search_ocr_and_transcripts(q={clean_q!r}) -> {len(hydrated)} assets"
    )
    state.add_assets(hydrated)
    return hydrated


def _tool_draft_smart_collection(
    state: _AgentState,
    *,
    name: str,
    rules: list[dict[str, Any]],
    match: str = "all",
) -> AskProposedCollection | None:
    clean_rules: list[SmartRule] = []
    for raw_r in rules:
        try:
            clean_rules.append(SmartRule.model_validate(raw_r))
        except Exception:
            continue
    if not clean_rules:
        return None
    ast = validate_smart_query(
        SmartQueryAst(
            match="any" if str(match).lower() == "any" else "all",
            rules=clean_rules,
        )
    )
    proposal = AskProposedCollection(
        name=(name or "Smart Collection Draft").strip()[:120] or "Smart Collection Draft",
        smart_query=ast,
    )
    state.proposed_collection = proposal
    state.tool_calls_summary.append(
        f"draft_smart_collection(name={proposal.name!r}, rules={len(ast.rules)})"
    )
    return proposal


def _tool_draft_photo_book(
    state: _AgentState,
    *,
    title: str,
    asset_ids: list[int],
    subtitle: str | None = None,
    max_assets: int = 20,
) -> AskProposedBook | None:
    # Restrict to real photo asset IDs present in our grounded results when possible
    valid_ids: list[int] = []
    for aid in asset_ids:
        int_id = int(aid)
        if int_id in valid_ids:
            continue
        asset = state.cited_by_id.get(int_id)
        if asset is None or asset.media_type == "photo":
            valid_ids.append(int_id)
        if len(valid_ids) >= max_assets:
            break
    if not valid_ids:
        valid_ids = [
            a.id for a in state.ordered_assets(limit=max_assets) if a.media_type == "photo"
        ]
    if not valid_ids:
        valid_ids = [a.id for a in state.ordered_assets(limit=max_assets)]
    if not valid_ids:
        return None
    proposal = AskProposedBook(
        title=(title or "Photo Book Draft").strip()[:140] or "Photo Book Draft",
        subtitle=(subtitle.strip()[:200] if subtitle and subtitle.strip() else None),
        asset_ids=valid_ids,
    )
    state.proposed_book = proposal
    state.tool_calls_summary.append(
        f"draft_photo_book(title={proposal.title!r}, assets={len(valid_ids)})"
    )
    return proposal


# ---------------------------------------------------------------------------
# Deterministic Local NLP Planner (Zero Cloud, Instant Fallback)
# ---------------------------------------------------------------------------


def _match_phrase(text_lower: str, phrase: str) -> bool:
    p = phrase.strip().lower()
    if len(p) < 2:
        return False
    return bool(re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text_lower))


def _extract_residual_keywords(
    question: str,
    consumed_phrases: list[str],
) -> str | None:
    cleaned = question
    for phrase in consumed_phrases:
        if phrase:
            cleaned = re.sub(
                r"(?<!\w)" + re.escape(phrase) + r"(?!\w)",
                " ",
                cleaned,
                flags=re.IGNORECASE,
            )
    tokens: list[str] = []
    for raw in _WORD_RE.findall(cleaned.lower()):
        tok = raw.strip("'")
        if len(tok) < 2 or tok.isdigit() or tok in _STOP_WORDS:
            continue
        if tok not in tokens:
            tokens.append(tok)
    return " ".join(tokens[:6]) if tokens else None


def _run_deterministic_plan(
    conn: sqlite3.Connection,
    question: str,
    vocab: _CatalogVocab,
    *,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
) -> tuple[_AgentState, str]:
    state = _AgentState()
    q_lower = question.lower()
    consumed: list[str] = []

    # 1. Extract people
    matched_people: list[tuple[int, str]] = []
    for pid, pname in vocab.people:
        if _match_phrase(q_lower, pname):
            matched_people.append((pid, pname))
            consumed.append(pname)

    # 2. Extract locations (country / city)
    matched_country: str | None = None
    for country in vocab.countries:
        if _match_phrase(q_lower, country):
            matched_country = country
            consumed.append(country)
            break

    matched_city: str | None = None
    for city in vocab.cities:
        if _match_phrase(q_lower, city):
            matched_city = city
            consumed.append(city)
            break

    # 3. Extract years
    years_found = sorted({int(y) for y in _YEAR_RE.findall(question)})
    year_min = years_found[0] if years_found else None
    year_max = years_found[-1] if years_found else None

    # 4. Media type & quality intents
    media_type: str | None = None
    if re.search(r"\b(?:videos?|clips?|footage)\b", q_lower):
        media_type = "video"
    elif re.search(r"\b(?:photos?|pictures?|portraits?|snapshots?)\b", q_lower) and not re.search(
        r"\bvideos?\b", q_lower
    ):
        media_type = "photo"

    wants_sharp = bool(re.search(r"\b(?:sharpest|sharp|crisp|in[- ]focus)\b", q_lower))
    wants_no_blinks = bool(
        re.search(
            r"\b(?:no\s+blinks?|without\s+(?:any\s+)?blinks?|without\s+blinking|excluding\s+blinks?|eyes\s+open|not\s+blinking)\b",
            q_lower,
        )
    )
    wants_best = bool(re.search(r"\b(?:best|highlights?|favorites?|top\s+\d*|keepers?)\b", q_lower))
    wants_ocr_receipt = bool(
        re.search(r"\b(?:receipts?|invoices?|screenshots?|documents?|ocr|text\s+in)\b", q_lower)
    )
    wants_transcript = bool(
        re.search(r"\b(?:said|spoke|spoken|transcript|talking|speech|mention(?:ed|s)?)\b", q_lower)
    )
    wants_trip = bool(re.search(r"\b(?:trips?|vacation|getaway|journey)\b", q_lower))
    wants_stats = bool(
        re.search(r"\b(?:how\s+many|stats|statistics|most\s+photographed|count)\b", q_lower)
    )
    wants_collection = bool(
        re.search(r"\b(?:smart\s+collection|collection|album|save\s+filter)\b", q_lower)
    )
    wants_book = bool(
        re.search(r"\b(?:photo\s*book|photobook|highlight\s+book|make\s+a\s+book|draft\s+.*book|\bbook\b)\b", q_lower)
    )

    sim_match = _SIMILAR_ID_RE.search(question)
    sort_by = "sharpness" if wants_sharp else ("aesthetic" if wants_best else None)

    residual_q = _extract_residual_keywords(question, consumed)

    # 5. Execute bounded read-only tools
    if sim_match:
        _tool_find_similar(conn, state, asset_id=int(sim_match.group(1)), limit=12)

    if wants_stats:
        _tool_get_person_stats(
            conn,
            state,
            person_name=matched_people[0][1] if len(matched_people) == 1 else None,
        )

    if wants_trip:
        _tool_list_trips(
            conn,
            state,
            include_latest_assets=True,
            trip_filter=matched_city or matched_country or residual_q,
            sort_by=sort_by,
        )

    if wants_ocr_receipt or wants_transcript:
        ocr_query = residual_q
        if not ocr_query and wants_ocr_receipt:
            for kw in ("receipt", "invoice", "screenshot"):
                if kw in q_lower:
                    ocr_query = kw
                    break
        _tool_search_ocr_and_transcripts(
            conn,
            state,
            query=ocr_query,
            include_clutter_receipts=wants_ocr_receipt,
            limit=20,
        )

    # Main catalog search whenever structured filters or residual keywords exist, or nothing matched yet
    has_structured = bool(
        matched_people
        or matched_country
        or matched_city
        or year_min
        or media_type
        or wants_sharp
        or wants_no_blinks
        or wants_best
    )
    if has_structured or residual_q or not state.cited_order:
        _tool_search_assets(
            conn,
            state,
            q=residual_q,
            person_ids=[p[0] for p in matched_people] or None,
            country=matched_country,
            city=matched_city,
            year_min=year_min,
            year_max=year_max,
            media_type=media_type,
            quality_sharpness="sharp" if wants_sharp else None,
            exclude_blinks=wants_no_blinks,
            exclude_clutter=wants_best and not wants_ocr_receipt,
            sort_by=sort_by,
            limit=24,
            query_embedder=query_embedder,
            visual_query_embedder=visual_query_embedder,
        )

    # 6. Build draft proposals (never mutating DB!)
    smart_rules: list[dict[str, Any]] = []
    label_parts: list[str] = []
    for _, pname in matched_people:
        smart_rules.append({"field": "person", "op": "eq", "value": pname})
        label_parts.append(pname)
    if matched_city:
        smart_rules.append({"field": "city", "op": "eq", "value": matched_city})
        label_parts.append(matched_city)
    elif matched_country:
        smart_rules.append({"field": "country", "op": "eq", "value": matched_country})
        label_parts.append(matched_country)
    if year_min is not None and year_max is not None and year_min == year_max:
        smart_rules.append({"field": "year", "op": "eq", "value": year_min})
        label_parts.append(str(year_min))
    else:
        if year_min is not None:
            smart_rules.append({"field": "year", "op": "gte", "value": year_min})
            label_parts.append(f"{year_min}-{year_max}")
        if year_max is not None:
            smart_rules.append({"field": "year", "op": "lte", "value": year_max})
    if media_type:
        smart_rules.append({"field": "media_type", "op": "eq", "value": media_type})
    if wants_sharp:
        smart_rules.append({"field": "quality_sharpness", "op": "eq", "value": "sharp"})
    if residual_q and not smart_rules:
        smart_rules.append({"field": "text", "op": "contains", "value": residual_q})
        label_parts.append(residual_q.title())

    draft_label = " — ".join(label_parts) if label_parts else (residual_q.title() if residual_q else "Curated Highlights")

    # Propose a Smart Collection when explicitly requested OR when combining 2+ structured constraints
    if smart_rules and (wants_collection or len(smart_rules) >= 2):
        _tool_draft_smart_collection(
            state,
            name=f"{draft_label} Collection" if not draft_label.lower().endswith("collection") else draft_label,
            rules=smart_rules,
        )

    if wants_book and state.cited_order:
        count_m = _BOOK_COUNT_RE.search(question)
        book_limit = max(4, min(int(count_m.group(1)), 36)) if count_m else 16
        book_title = f"{draft_label} Highlights" if label_parts else "Mirrormere Highlights"
        subtitle_bits = []
        if matched_city or matched_country:
            subtitle_bits.append(matched_city or matched_country or "")
        if year_min is not None:
            subtitle_bits.append(str(year_min) if year_min == year_max else f"{year_min}–{year_max}")
        if wants_no_blinks:
            subtitle_bits.append("Sharp, eyes-open picks")
        _tool_draft_photo_book(
            state,
            title=book_title,
            subtitle=" • ".join(b for b in subtitle_bits if b) or "Drafted by Ask Mirrormere",
            asset_ids=state.cited_order[:book_limit],
            max_assets=book_limit,
        )

    # 7. Compose concise grounded answer
    cited = state.ordered_assets(limit=24)
    answer_lines: list[str] = []
    if state.person_stats:
        top_stats = ", ".join(
            f"{s['name']} ({s['asset_count']} photos)" for s in state.person_stats[:5]
        )
        answer_lines.append(f"People summary: {top_stats}.")

    if state.trips and wants_trip:
        trip_names = ", ".join(
            f"{t['name']} ({t['asset_count']} items)" for t in state.trips[:4]
        )
        answer_lines.append(f"Trips found: {trip_names}.")

    if cited:
        constraint_bits: list[str] = []
        if matched_people:
            constraint_bits.append("featuring " + ", ".join(p[1] for p in matched_people))
        if matched_city or matched_country:
            constraint_bits.append("in " + (matched_city or matched_country or ""))
        if year_min is not None:
            constraint_bits.append(
                f"from {year_min}" if year_min == year_max else f"from {year_min}–{year_max}"
            )
        if wants_no_blinks:
            constraint_bits.append("excluding blinks")
        if wants_sharp:
            constraint_bits.append("ranked by sharpness")

        clause = (" " + ", ".join(constraint_bits)) if constraint_bits else ""
        answer_lines.append(f"Found {len(cited)} matching items{clause}.")
        if state.proposed_collection is not None:
            answer_lines.append(
                f"Prepared a Smart Collection draft: \"{state.proposed_collection.name}\"."
            )
        if state.proposed_book is not None:
            answer_lines.append(
                f"Drafted a {len(state.proposed_book.asset_ids)}-photo book: \"{state.proposed_book.title}\"."
            )
    elif not answer_lines:
        answer_lines.append(
            "I couldn't find any catalog items matching that exact request yet. "
            "Try broadening the date, location, or keyword."
        )

    return state, " ".join(answer_lines)


# ---------------------------------------------------------------------------
# Structured LLM Plan Execution (Shared by Local llama-server & Opt-In Cloud)
# ---------------------------------------------------------------------------


def _build_planner_prompt(req: AskRequest, vocab: _CatalogVocab, baseline_summary: str) -> str:
    vocab_payload = {
        "people": [{"id": pid, "name": pname} for pid, pname in vocab.people[:40]],
        "countries": vocab.countries[:40],
        "cities": vocab.cities[:40],
        "years": vocab.years[:20],
        "trips": [t["name"] for t in vocab.trips[:10]],
    }
    history_tail = [
        {"role": m.role, "content": m.content[:300]} for m in req.history[-4:]
    ]
    return (
        "You are Ask Mirrormere, a private, strictly read-only photo library curator.\n"
        "Respond with a single JSON object matching:\n"
        "{\n"
        '  "answer": "concise plain-English answer referencing grounded findings",\n'
        '  "tool_calls": [\n'
        '    {"tool": "search_assets|find_similar|get_person_stats|list_trips|search_ocr_and_transcripts", "args": {...}}\n'
        "  ],\n"
        '  "proposed_collection": {"name": "...", "match": "all", "rules": [{"field": "...", "op": "eq", "value": "..."}]} | null,\n'
        '  "proposed_book": {"title": "...", "subtitle": "...", "asset_ids": [1, 2]} | null\n'
        "}\n"
        "Never invent mutation tools. Only use fields from SmartRuleField "
        "(rating, flag, media_type, country, region, city, year, tag, quality_sharpness, person, text, aesthetic_score).\n"
        f"Catalog vocabulary: {json.dumps(vocab_payload, ensure_ascii=False)}\n"
        f"Recent conversation: {json.dumps(history_tail, ensure_ascii=False)}\n"
        f"Pre-fetched catalog summary: {baseline_summary}\n"
        f"User question: {req.question}"
    )


def _execute_llm_plan(
    conn: sqlite3.Connection,
    plan: dict[str, Any],
    state: _AgentState,
    *,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
) -> str | None:
    """Safely execute allowlisted read-only/draft-only tool calls from an LLM JSON plan."""
    raw_calls = plan.get("tool_calls")
    if isinstance(raw_calls, list):
        for entry in raw_calls[:5]:
            if not isinstance(entry, dict):
                continue
            tool_name = str(entry.get("tool") or entry.get("name") or "").strip()
            if tool_name not in ALLOWED_ASK_TOOLS:
                continue
            args = entry.get("args") if isinstance(entry.get("args"), dict) else {}

            if tool_name == "search_assets":
                raw_pids = args.get("person_ids")
                pids = [int(x) for x in raw_pids] if isinstance(raw_pids, list) else None
                _tool_search_assets(
                    conn,
                    state,
                    q=str(args["q"]) if args.get("q") else None,
                    person_ids=pids,
                    country=str(args["country"]) if args.get("country") else None,
                    city=str(args["city"]) if args.get("city") else None,
                    year_min=int(args["year_min"]) if args.get("year_min") is not None else None,
                    year_max=int(args["year_max"]) if args.get("year_max") is not None else None,
                    media_type=str(args["media_type"]) if args.get("media_type") else None,
                    min_rating=int(args["min_rating"]) if args.get("min_rating") is not None else None,
                    quality_sharpness=str(args["quality_sharpness"]) if args.get("quality_sharpness") else None,
                    exclude_blinks=bool(args.get("exclude_blinks", False)),
                    exclude_clutter=bool(args.get("exclude_clutter", False)),
                    sort_by=str(args["sort_by"]) if args.get("sort_by") else None,
                    limit=int(args.get("limit", 20)),
                    query_embedder=query_embedder,
                    visual_query_embedder=visual_query_embedder,
                )
            elif tool_name == "find_similar" and args.get("asset_id") is not None:
                _tool_find_similar(
                    conn,
                    state,
                    asset_id=int(args["asset_id"]),
                    limit=int(args.get("limit", 12)),
                )
            elif tool_name == "get_person_stats":
                _tool_get_person_stats(
                    conn,
                    state,
                    person_name=str(args["person_name"]) if args.get("person_name") else None,
                )
            elif tool_name == "list_trips":
                _tool_list_trips(
                    conn,
                    state,
                    limit=int(args.get("limit", 8)),
                    include_latest_assets=bool(args.get("include_latest_assets", True)),
                    trip_filter=str(args["trip_filter"]) if args.get("trip_filter") else None,
                )
            elif tool_name == "search_ocr_and_transcripts":
                _tool_search_ocr_and_transcripts(
                    conn,
                    state,
                    query=str(args["query"]) if args.get("query") else None,
                    include_clutter_receipts=bool(args.get("include_clutter_receipts", False)),
                    limit=int(args.get("limit", 20)),
                )
            elif tool_name == "draft_smart_collection" and isinstance(args.get("rules"), list):
                _tool_draft_smart_collection(
                    state,
                    name=str(args.get("name") or "Smart Collection"),
                    rules=args["rules"],
                    match=str(args.get("match", "all")),
                )
            elif tool_name == "draft_photo_book":
                raw_ids = args.get("asset_ids")
                aids = [int(x) for x in raw_ids] if isinstance(raw_ids, list) else state.cited_order
                _tool_draft_photo_book(
                    state,
                    title=str(args.get("title") or "Photo Book Draft"),
                    subtitle=str(args["subtitle"]) if args.get("subtitle") else None,
                    asset_ids=aids,
                )

    prop_col = plan.get("proposed_collection")
    if isinstance(prop_col, dict):
        rules = prop_col.get("rules")
        if isinstance(prop_col.get("smart_query"), dict):
            rules = prop_col["smart_query"].get("rules")
        if isinstance(rules, list) and rules:
            _tool_draft_smart_collection(
                state,
                name=str(prop_col.get("name") or "Smart Collection"),
                rules=rules,
                match=str(prop_col.get("match") or "all"),
            )

    prop_book = plan.get("proposed_book")
    if isinstance(prop_book, dict) and prop_book.get("title"):
        raw_ids = prop_book.get("asset_ids")
        aids = [int(x) for x in raw_ids] if isinstance(raw_ids, list) and raw_ids else state.cited_order
        _tool_draft_photo_book(
            state,
            title=str(prop_book["title"]),
            subtitle=str(prop_book["subtitle"]) if prop_book.get("subtitle") else None,
            asset_ids=aids,
        )

    ans = plan.get("answer")
    return str(ans).strip() if isinstance(ans, str) and ans.strip() else None


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _try_local_llama_plan(
    base_url: str,
    prompt: str,
    *,
    llama_client: httpx.Client | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Politely attempt a structured JSON plan call on local llama-server (never autoloading unloaded models)."""
    own_client = llama_client is None
    client = llama_client if llama_client is not None else httpx.Client(timeout=LOCAL_CHAT_TIMEOUT_S)
    try:
        probe = probe_llama_server(base_url, timeout=LOCAL_PROBE_TIMEOUT_S, client=client)
        if not probe.reachable:
            return None

        loaded_models = [m.id for m in probe.models if m.loaded]
        if not loaded_models:
            # Never force-load a cold model during an interactive Ask query
            return None

        model_id = loaded_models[0]
        url = f"{base_url.rstrip('/')}/v1/chat/completions"
        messages = [
            {
                "role": "system",
                "content": "You are a private local photo catalog assistant. Return strictly valid JSON.",
            },
            {"role": "user", "content": prompt},
        ]
        attempts: list[dict[str, Any]] = [
            {
                "model": model_id,
                "temperature": 0.1,
                "max_tokens": 512,
                "response_format": {"type": "json_object"},
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": messages,
            },
            {
                "model": model_id,
                "temperature": 0.1,
                "max_tokens": 512,
                "response_format": {"type": "json_object"},
                "messages": messages,
            },
            {
                "model": model_id,
                "temperature": 0.1,
                "max_tokens": 512,
                "messages": messages,
            },
        ]
        resp: httpx.Response | None = None
        for idx, payload in enumerate(attempts):
            resp = client.post(url, json=payload, timeout=LOCAL_CHAT_TIMEOUT_S)
            if resp.status_code not in (400, 422) or idx == len(attempts) - 1:
                break
        if resp is None or resp.status_code != 200:
            return None
        body = resp.json()
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            return None
        content = choices[0].get("message", {}).get("content", "")
        parsed = _extract_json_object(str(content))
        if parsed is None:
            return None
        return parsed, model_id
    except Exception as exc:
        logger.debug("Local llama-server ask fallback triggered: %s", exc)
        return None
    finally:
        if own_client:
            client.close()


def _guardrail_code_for_reason(reason: str | None) -> str:
    if reason == "blocked_offline":
        return "CLOUD_OFFLINE"
    if reason == "blocked_budget":
        return "CLOUD_BUDGET_EXCEEDED"
    return "CLOUD_UNAPPROVED"


def _compute_text_cost_usd(model_id: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = _TEXT_MODEL_PRICING_PER_M.get(model_id, (3.00, 15.00))
    return round(
        (max(0, int(input_tokens)) / 1_000_000.0) * in_rate
        + (max(0, int(output_tokens)) / 1_000_000.0) * out_rate,
        6,
    )


def run_ask_agent(
    db: Database,
    config: BootstrapConfig,
    req: AskRequest,
    *,
    llama_client: httpx.Client | None = None,
    cloud_transport: CloudTransport | None = None,
    query_embedder: Callable[[str], Any] | None = None,
    visual_query_embedder: Callable[[str], Any] | None = None,
) -> AskResponse:
    """Execute an 'Ask Mirrormere' conversational curation query (strictly read-only & draft-only)."""
    question = (req.question or "").strip()
    if not question:
        raise ValueError("Question must not be empty")

    # Cloud mode enforces 5-layer guardrail FIRST before any catalog or network work
    if req.provider == "cloud":
        guardrail_error: CloudGuardrailError | None = None
        cloud_model_id = DEFAULT_CLOUD_ASK_MODEL
        cloud_provider = normalize_cloud_provider("gemini")
        with db.write_tx() as wconn:
            ok, block_reason, approval = validate_cloud_approval(wconn, req.approval_id, [])
            if ok and approval is not None and str(approval.get("operation_type")) != "cloud_ask":
                ok = False
                block_reason = "blocked_unapproved"

            approval_provider = (approval or {}).get("provider")
            cloud_provider = (
                normalize_cloud_provider(str(approval_provider))
                if approval_provider
                else get_task_cloud_provider(wconn, "cloud_ask")
            )
            if cloud_provider == "openai_compat":
                default_provider_model = resolve_openai_compat_reasoning_model(wconn)
            elif cloud_provider == "anthropic":
                default_provider_model = resolve_anthropic_reasoning_model(wconn)
            else:
                default_provider_model = (
                    get_setting(wconn, "cloud_model_default")
                    or get_setting(wconn, "cloud_model_reasoning")
                    or DEFAULT_CLOUD_ASK_MODEL
                )
            if not ok:
                status_val: CloudLedgerStatus = (
                    block_reason
                    if block_reason in ("blocked_offline", "blocked_budget", "blocked_unapproved")
                    else "blocked_unapproved"
                )  # type: ignore[assignment]
                code = _guardrail_code_for_reason(block_reason)
                model_for_log = (
                    str(approval["model_id"])
                    if approval is not None and approval.get("model_id")
                    else default_provider_model
                )
                msg = (
                    "Global Offline Mode is enabled; cloud Ask Mirrormere is blocked."
                    if status_val == "blocked_offline"
                    else (
                        "Monthly cloud AI budget would be exceeded."
                        if status_val == "blocked_budget"
                        else "Valid approved cloud_ask approval_id is required for cloud Ask Mirrormere."
                    )
                )
                record_ai_usage(
                    wconn,
                    approval_id=req.approval_id,
                    provider=cloud_provider,
                    model_id=model_for_log,
                    operation_type="cloud_ask",
                    status=status_val,
                    estimated_cost_usd=0.0,
                    error_message=msg,
                )
                guardrail_error = CloudGuardrailError(code, msg)
            else:
                assert approval is not None
                cloud_model_id = str(approval.get("model_id") or default_provider_model)

        if guardrail_error is not None:
            raise guardrail_error

        # Resolve transport (strictly text + metadata only; zero raw image uploads)
        transport = cloud_transport
        if transport is None:
            secret_name = secret_name_for_provider(cloud_provider)
            api_key = get_secret(secret_name, data_dir=config.data_dir)
            if not api_key:
                missing_label = provider_display_name(cloud_provider)
                with db.write_tx() as wconn:
                    record_ai_usage(
                        wconn,
                        approval_id=req.approval_id,
                        provider=cloud_provider,
                        model_id=cloud_model_id,
                        operation_type="cloud_ask",
                        status="blocked_unapproved",
                        estimated_cost_usd=0.0,
                        error_message=f"{missing_label} API key is not configured.",
                    )
                raise CloudGuardrailError(
                    "CLOUD_API_KEY_MISSING",
                    f"{missing_label} API key is not configured.",
                )
            base_url: str | None = None
            if cloud_provider == "openai_compat":
                with db.read_conn() as rconn:
                    base_url = (
                        get_setting(
                            rconn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL
                        )
                        or DEFAULT_OPENAI_COMPAT_BASE_URL
                    ).strip()
            transport = build_cloud_transport(cloud_provider, api_key, base_url=base_url)

        with db.read_conn() as rconn:
            vocab = _load_catalog_vocab(rconn)
            state, baseline_answer = _run_deterministic_plan(
                rconn,
                question,
                vocab,
                query_embedder=query_embedder,
                visual_query_embedder=visual_query_embedder,
            )

        compact_assets = [
            {
                "id": a.id,
                "filename": a.filename,
                "media_type": a.media_type,
                "captured_at": a.captured_at,
                "location": a.location_short,
                "rating": a.rating,
                "sharpness": a.sharpness_score,
                "scene": a.scene_summary,
                "matched_timestamp_sec": a.matched_timestamp_sec,
            }
            for a in state.ordered_assets(limit=16)
        ]
        prompt = _build_planner_prompt(
            req,
            vocab,
            f"{baseline_answer} Grounded assets: {json.dumps(compact_assets, ensure_ascii=False)}",
        )
        schema = {
            "type": "object",
            "properties": {
                "answer": {"type": "string"},
                "tool_calls": {"type": "array"},
                "proposed_collection": {"type": "object"},
                "proposed_book": {"type": "object"},
            },
            "required": ["answer"],
        }

        t0 = time.perf_counter()
        try:
            cloud_resp = transport.generate_json(cloud_model_id, prompt, [], schema)
            latency_ms = int((time.perf_counter() - t0) * 1000)
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            with db.write_tx() as wconn:
                record_ai_usage(
                    wconn,
                    approval_id=req.approval_id,
                    provider=cloud_provider,
                    model_id=cloud_model_id,
                    operation_type="cloud_ask",
                    status="failed",
                    estimated_cost_usd=0.0,
                    latency_ms=latency_ms,
                    error_message=str(exc)[:500],
                )
            raise

        with db.read_conn() as rconn:
            llm_answer = _execute_llm_plan(
                rconn,
                cloud_resp.data,
                state,
                query_embedder=query_embedder,
                visual_query_embedder=visual_query_embedder,
            )

        with db.write_tx() as wconn:
            actual_cost = compute_cloud_text_cost_usd(
                wconn,
                cloud_provider,
                cloud_model_id,
                cloud_resp.input_tokens,
                cloud_resp.output_tokens,
            )
            if req.approval_id is not None:
                mark_approval_consumed(wconn, int(req.approval_id))
            record_ai_usage(
                wconn,
                approval_id=req.approval_id,
                provider=cloud_provider,
                model_id=cloud_model_id,
                operation_type="cloud_ask",
                status="succeeded",
                input_tokens=cloud_resp.input_tokens,
                output_tokens=cloud_resp.output_tokens,
                estimated_cost_usd=actual_cost,
                latency_ms=latency_ms,
                http_status=cloud_resp.http_status,
            )

        return AskResponse(
            answer=llm_answer or baseline_answer,
            provider_used=f"cloud:{cloud_model_id}",
            cited_assets=state.ordered_assets(limit=24),
            proposed_collection=state.proposed_collection,
            proposed_book=state.proposed_book,
            tool_calls_summary=state.tool_calls_summary,
        )

    # Local mode (default, zero cloud!)
    with db.read_conn() as rconn:
        llama_base_url = _read_setting_with_aliases(
            rconn, ("vlm_base_url", "llama_base_url"), DEFAULT_LLAMA_BASE_URL
        ).strip()
        vocab = _load_catalog_vocab(rconn)
        state, baseline_answer = _run_deterministic_plan(
            rconn,
            question,
            vocab,
            query_embedder=query_embedder,
            visual_query_embedder=visual_query_embedder,
        )

    compact_assets = [
        {
            "id": a.id,
            "filename": a.filename,
            "media_type": a.media_type,
            "captured_at": a.captured_at,
            "location": a.location_short,
            "rating": a.rating,
            "scene": a.scene_summary,
        }
        for a in state.ordered_assets(limit=12)
    ]
    prompt = _build_planner_prompt(
        req,
        vocab,
        f"{baseline_answer} Grounded assets: {json.dumps(compact_assets, ensure_ascii=False)}",
    )

    llama_result = _try_local_llama_plan(llama_base_url, prompt, llama_client=llama_client)
    if llama_result is not None:
        plan_data, model_id = llama_result
        with db.read_conn() as rconn:
            llm_answer = _execute_llm_plan(
                rconn,
                plan_data,
                state,
                query_embedder=query_embedder,
                visual_query_embedder=visual_query_embedder,
            )
        return AskResponse(
            answer=llm_answer or baseline_answer,
            provider_used=f"local:{model_id}",
            cited_assets=state.ordered_assets(limit=24),
            proposed_collection=state.proposed_collection,
            proposed_book=state.proposed_book,
            tool_calls_summary=state.tool_calls_summary,
        )

    return AskResponse(
        answer=baseline_answer,
        provider_used="local:deterministic",
        cited_assets=state.ordered_assets(limit=24),
        proposed_collection=state.proposed_collection,
        proposed_book=state.proposed_book,
        tool_calls_summary=state.tool_calls_summary,
    )
