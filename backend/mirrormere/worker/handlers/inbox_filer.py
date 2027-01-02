"""Smart Folder Suggestion Engine, Catalog-Preserving Atomic Filer & Safe Inbox Trash."""

from __future__ import annotations

import calendar
import hashlib
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mirrormere.db.connection import Database
from mirrormere.db.queries import folders as folders_q
from mirrormere.db.queries import inbox as inbox_q

logger = logging.getLogger(__name__)

_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_FULL_MONTH_NAMES = [calendar.month_name[m] for m in range(1, 13)]
_ABBR_MONTH_NAMES = [calendar.month_abbr[m] for m in range(1, 13)]
_MONTH_NAME_TO_NUM: dict[str, int] = {}
for _m in range(1, 13):
    _MONTH_NAME_TO_NUM[calendar.month_name[_m].casefold()] = _m
    _MONTH_NAME_TO_NUM[calendar.month_abbr[_m].casefold()] = _m

_MONTH_FULL_RE = re.compile(
    r"\b(" + "|".join(_FULL_MONTH_NAMES) + r")\b",
    re.IGNORECASE,
)
_MONTH_ABBR_RE = re.compile(
    r"\b(" + "|".join(_ABBR_MONTH_NAMES) + r")\b",
    re.IGNORECASE,
)
_YYYY_MM_RE = re.compile(r"\b(19\d{2}|20\d{2})[-_](0[1-9]|1[0-2])\b")
_SAFE_TOKEN_RE = re.compile(r"[^A-Za-z0-9_-]+")
_WORD_SPLIT_RE = re.compile(r"[^a-z0-9]+")

_HASH_CHUNK_BYTES = 1024 * 1024
_EVENT_GAP_SECONDS = 6 * 3600


def _parse_iso_dt(raw: str) -> datetime | None:
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _month_full(month: int) -> str:
    return calendar.month_name[max(1, min(12, int(month)))]


def _month_abbr(month: int) -> str:
    return calendar.month_abbr[max(1, min(12, int(month)))]


def _extract_folder_date_scope(folder: str) -> tuple[int | None, int | None]:
    """Extract explicit (year, month) encoded in a folder path name, if any."""
    ym_match = _YYYY_MM_RE.search(folder)
    if ym_match:
        return int(ym_match.group(1)), int(ym_match.group(2))

    years = [int(y) for y in _YEAR_RE.findall(folder)]
    year = years[-1] if years else None

    month: int | None = None
    m_full = _MONTH_FULL_RE.search(folder)
    if m_full:
        month = _MONTH_NAME_TO_NUM.get(m_full.group(1).casefold())
    else:
        m_abbr = _MONTH_ABBR_RE.search(folder)
        if m_abbr:
            month = _MONTH_NAME_TO_NUM.get(m_abbr.group(1).casefold())
        elif year is not None:
            for seg in folder.split("/"):
                if len(seg) == 2 and seg.isdigit() and 1 <= int(seg) <= 12:
                    month = int(seg)
                    break

    return year, month


def _templatize_folder(folder: str) -> tuple[str | None, bool, bool]:
    """Convert a concrete dated folder into a reusable template string.

    Returns (template_str_or_None, has_year_placeholder, has_month_placeholder).
    Example: '2026/Kids/November 2026' -> ('{YYYY}/Kids/{Month} {YYYY}', True, True)
    """
    has_year = False
    has_month = False
    parts: list[str] = []

    for seg in folder.split("/"):
        updated = seg
        if _YYYY_MM_RE.search(updated):
            updated = _YYYY_MM_RE.sub("{YYYY}-{MM}", updated)
            has_year = True
            has_month = True
        else:
            if _MONTH_FULL_RE.search(updated):
                updated = _MONTH_FULL_RE.sub("{Month}", updated)
                has_month = True
            elif _MONTH_ABBR_RE.search(updated):
                updated = _MONTH_ABBR_RE.sub("{Mon}", updated)
                has_month = True
            elif len(updated) == 2 and updated.isdigit() and 1 <= int(updated) <= 12 and has_year:
                updated = "{MM}"
                has_month = True

            if _YEAR_RE.search(updated):
                updated = _YEAR_RE.sub("{YYYY}", updated)
                has_year = True

        parts.append(updated)

    if not has_year and not has_month:
        return None, False, False
    return "/".join(parts), has_year, has_month


def _instantiate_template(template: str, year: int, month: int, city: str | None = None) -> str:
    rendered = (
        template.replace("{YYYY}", f"{int(year):04d}")
        .replace("{Month}", _month_full(month))
        .replace("{Mon}", _month_abbr(month))
        .replace("{MM}", f"{int(month):02d}")
    )
    if city is not None:
        rendered = rendered.replace("{City}", city.strip())
    return rendered.strip("/")


def _folder_static_label(template: str) -> str:
    """Return a concise human-readable label for the non-date portion of a template."""
    segments: list[str] = []
    for seg in template.split("/"):
        stripped = (
            seg.replace("{YYYY}", "")
            .replace("{Month}", "")
            .replace("{Mon}", "")
            .replace("{MM}", "")
            .replace("{City}", "")
            .strip(" -_/")
        )
        if stripped:
            segments.append(stripped)
    return "/".join(segments) if segments else template


@dataclass(slots=True)
class _TemplateProfile:
    template: str
    has_year: bool
    has_month: bool
    folder_count: int = 0
    total_assets: int = 0
    people: Counter[str] = field(default_factory=Counter)
    cities: Counter[str] = field(default_factory=Counter)
    tags: Counter[str] = field(default_factory=Counter)


@dataclass(slots=True)
class _CandidateScore:
    folder: str
    is_new_folder: bool
    score: float
    reason: str


def _tokenize_folder_name(folder: str) -> set[str]:
    return {tok for tok in _WORD_SPLIT_RE.split(folder.casefold()) if len(tok) >= 3}


def _weighted_people_similarity(
    query_people: set[str],
    target_people: Counter[str],
    person_idf: dict[str, float],
) -> tuple[float, list[str]]:
    if not query_people or not target_people:
        return 0.0, []
    total_target = sum(target_people.values())
    if total_target <= 0:
        return 0.0, []

    matched: list[str] = []
    matched_weight = 0.0
    query_weight = 0.0
    for person in sorted(query_people):
        idf = person_idf.get(person, 1.0)
        query_weight += idf
        cnt = target_people.get(person, 0)
        if cnt > 0:
            matched.append(person)
            # Concentration of this person within the folder/template
            prominence = min(1.0, (cnt / max(1, total_target)) * 2.5 + 0.35)
            matched_weight += idf * prominence

    if not matched or query_weight <= 0.0:
        return 0.0, []
    return min(1.0, matched_weight / query_weight), matched


def _tag_overlap(query_tags: set[str], target_tags: Counter[str], folder_tokens: set[str]) -> tuple[float, list[str]]:
    if not query_tags:
        return 0.0, []
    top_target = {tag for tag, _ in target_tags.most_common(25)}
    matched = sorted(query_tags & (top_target | folder_tokens))
    if not matched:
        return 0.0, []
    ratio = len(matched) / max(1, min(len(query_tags), 6))
    return min(1.0, ratio), matched[:3]


def _group_signals_into_events(
    signals_list: list[inbox_q.AssetSuggestionSignals],
) -> list[list[inbox_q.AssetSuggestionSignals]]:
    """Partition assets into <=6h continuous shoot/event batches."""
    if not signals_list:
        return []
    ordered = sorted(
        signals_list,
        key=lambda s: (s.captured_at_utc, s.asset_id),
    )
    max_gap = timedelta(seconds=_EVENT_GAP_SECONDS)
    groups: list[list[inbox_q.AssetSuggestionSignals]] = []
    prev_dt: datetime | None = None

    for item in ordered:
        cur_dt = _parse_iso_dt(item.captured_at_utc)
        if not groups:
            groups.append([item])
        else:
            prev_item = groups[-1][-1]
            if prev_dt is not None and cur_dt is not None:
                same_group = abs(cur_dt - prev_dt) <= max_gap
            else:
                same_group = (
                    prev_item.captured_year == item.captured_year
                    and prev_item.captured_month == item.captured_month
                    and prev_item.captured_day == item.captured_day
                )
            if same_group:
                groups[-1].append(item)
            else:
                groups.append([item])
        prev_dt = cur_dt

    return groups


def _detect_home_city(city_totals: Counter[str]) -> str | None:
    if not city_totals:
        return None
    total = sum(city_totals.values())
    top_city, top_cnt = city_totals.most_common(1)[0]
    if total >= 5 and (top_cnt / total) >= 0.40:
        return top_city
    if len(city_totals) == 1 and top_cnt >= 3:
        return top_city
    return None


def _learn_library_templates(
    profiles: dict[str, inbox_q.FolderProfile],
) -> tuple[dict[str, _TemplateProfile], str, str]:
    """Learn recurring folder templates, default date template, and trip template from catalog."""
    templates: dict[str, _TemplateProfile] = {}
    pure_date_template_counts: Counter[str] = Counter()
    trip_template_counts: Counter[str] = Counter()

    for folder, prof in profiles.items():
        tmpl, has_year, has_month = _templatize_folder(folder)
        if tmpl is not None:
            tprof = templates.get(tmpl)
            if tprof is None:
                tprof = _TemplateProfile(
                    template=tmpl,
                    has_year=has_year,
                    has_month=has_month,
                )
                templates[tmpl] = tprof
            tprof.folder_count += 1
            tprof.total_assets += prof.asset_count
            tprof.people.update(prof.people)
            tprof.cities.update(prof.cities)
            tprof.tags.update(prof.tags)

            # Check if template is purely chronological (no extra static category words)
            static_label = _folder_static_label(tmpl)
            if not static_label and has_year and has_month:
                pure_date_template_counts[tmpl] += 1

        # Detect if this folder encodes a city name from its own assets -> learn trip template
        if prof.cities:
            top_city = prof.cities.most_common(1)[0][0]
            if top_city and len(top_city) >= 3:
                city_re = re.compile(re.escape(top_city), re.IGNORECASE)
                if city_re.search(folder):
                    base_tmpl = tmpl if tmpl is not None else folder
                    trip_tmpl = city_re.sub("{City}", base_tmpl)
                    if "{City}" in trip_tmpl:
                        trip_template_counts[trip_tmpl] += 1

    default_date_tmpl = (
        pure_date_template_counts.most_common(1)[0][0]
        if pure_date_template_counts
        else "{YYYY}/{Month} {YYYY}"
    )
    default_trip_tmpl = (
        trip_template_counts.most_common(1)[0][0]
        if trip_template_counts
        else "{YYYY}/{City} {Month} {YYYY}"
    )
    return templates, default_date_tmpl, default_trip_tmpl


def _score_candidates_for_profile_context(
    *,
    year: int,
    month: int,
    people: set[str],
    city: str | None,
    admin1: str | None,
    country: str | None,
    tags: set[str],
    existing_folders_set: set[str],
    profiles: dict[str, inbox_q.FolderProfile],
    templates: dict[str, _TemplateProfile],
    person_idf: dict[str, float],
    home_city: str | None,
    default_date_tmpl: str,
    default_trip_tmpl: str,
) -> dict[str, _CandidateScore]:
    """Score existing folders and synthesized new-folder proposals for a metadata context."""
    candidates: dict[str, _CandidateScore] = {}
    month_label = f"{_month_abbr(month)} {year}"

    def _keep_best(cand: _CandidateScore) -> None:
        prev = candidates.get(cand.folder)
        if prev is None or cand.score > prev.score:
            candidates[cand.folder] = cand

    # 1. Score existing folders in the target main library
    for folder, prof in profiles.items():
        score = 0.0
        reasons: list[str] = []

        # People affinity (up to 0.44)
        p_sim, matched_people = _weighted_people_similarity(people, prof.people, person_idf)
        if p_sim > 0.0:
            score += 0.44 * p_sim
            reasons.append(f"matches {', '.join(matched_people[:2])}")

        # Date affinity & mismatch guard
        f_year, f_month = _extract_folder_date_scope(folder)
        if (year, month) in prof.year_months or (f_year == year and f_month == month):
            score += 0.30
            reasons.append(month_label)
        elif f_month is not None and (f_month != month or (f_year is not None and f_year != year)):
            # Folder is explicitly named for a different month/year -> strongly penalize
            score -= 0.45
        elif f_year is not None and f_year != year:
            score -= 0.30
        elif year in prof.years and f_month is None:
            score += 0.14
            reasons.append(str(year))

        # Location affinity (up to 0.24)
        folder_lower = folder.casefold()
        if city:
            city_lower = city.casefold()
            city_in_name = city_lower in folder_lower
            city_in_prof = any(c.casefold() == city_lower for c in prof.cities)
            if city_in_name:
                score += 0.24
                reasons.append(f"location {city}")
            elif city_in_prof:
                # Non-home city gets full boost; home city gets modest boost
                is_home = home_city is not None and city_lower == home_city.casefold()
                score += 0.08 if is_home else 0.18
                reasons.append(f"location {city}")
        elif admin1 and any(a.casefold() == admin1.casefold() for a in prof.admin1s):
            score += 0.08
            reasons.append(admin1)
        elif country and any(c.casefold() == country.casefold() for c in prof.countries):
            score += 0.05

        # VLM tag / topic affinity (up to 0.14)
        t_sim, matched_tags = _tag_overlap(tags, prof.tags, _tokenize_folder_name(folder))
        if t_sim > 0.0:
            score += 0.14 * t_sim
            if not matched_people:
                reasons.append(f"tags: {', '.join(matched_tags[:2])}")

        if score > 0.08:
            reason_text = (
                "Existing folder · " + ", ".join(reasons)
                if reasons
                else "Matches existing library folder"
            )
            _keep_best(
                _CandidateScore(
                    folder=folder,
                    is_new_folder=False,
                    score=score,
                    reason=reason_text,
                )
            )

    # 2. Synthesize new-folder proposals from learned recurring templates
    for tmpl, tprof in templates.items():
        if not tprof.has_month:
            continue
        proposed = _instantiate_template(tmpl, year, month)
        if not proposed or proposed in existing_folders_set:
            continue

        static_label = _folder_static_label(tmpl)
        # Skip templates that appear to be one-off city/event names unless they recur or match
        p_sim, matched_people = _weighted_people_similarity(people, tprof.people, person_idf)
        t_sim, matched_tags = _tag_overlap(tags, tprof.tags, _tokenize_folder_name(static_label))

        is_pure_date = not static_label
        if not is_pure_date and p_sim <= 0.0 and t_sim <= 0.0:
            continue

        score = 0.28  # Exact target year+month match
        reasons: list[str] = []

        if p_sim > 0.0:
            score += 0.44 * p_sim
            reasons.append(f"matches {', '.join(matched_people[:2])}")
        if t_sim > 0.0:
            score += 0.14 * t_sim
            if not matched_people:
                reasons.append(f"tags: {', '.join(matched_tags[:2])}")
        if tprof.folder_count >= 2:
            score += 0.12
        elif tprof.folder_count == 1 and p_sim > 0.0:
            score += 0.06

        if static_label:
            reason_prefix = f"New {static_label} folder for {month_label}"
        else:
            reason_prefix = f"New chronological folder for {month_label}"
        reason_text = f"{reason_prefix} ({', '.join(reasons)})" if reasons else reason_prefix

        _keep_best(
            _CandidateScore(
                folder=proposed,
                is_new_folder=True,
                score=score,
                reason=reason_text,
            )
        )

    # 3. Synthesize trip / city folder proposal when a city is present
    if city:
        is_home = home_city is not None and city.casefold() == home_city.casefold()
        trip_proposed = _instantiate_template(default_trip_tmpl, year, month, city=city)
        if trip_proposed and trip_proposed not in existing_folders_set:
            # Stronger score when city is distinct from home city (likely a trip!)
            trip_score = 0.34 if is_home else 0.56
            if not is_home:
                trip_reason = f"New trip folder for {city} in {month_label}"
            else:
                trip_reason = f"New location folder for {city} in {month_label}"
            _keep_best(
                _CandidateScore(
                    folder=trip_proposed,
                    is_new_folder=True,
                    score=trip_score,
                    reason=trip_reason,
                )
            )

    # 4. Synthesize clean chronological fallback folder matching library convention
    date_proposed = _instantiate_template(default_date_tmpl, year, month)
    if date_proposed:
        is_new = date_proposed not in existing_folders_set
        date_score = 0.36 if not is_new else 0.32
        date_reason = (
            f"Existing chronological folder for {month_label}"
            if not is_new
            else f"Chronological folder for {month_label}"
        )
        _keep_best(
            _CandidateScore(
                folder=date_proposed,
                is_new_folder=is_new,
                score=date_score,
                reason=date_reason,
            )
        )

    return candidates


def _score_to_confidence(raw_score: float) -> float:
    # Smooth bounded mapping into [0.25, 0.98]
    clamped = max(0.0, raw_score)
    conf = 0.25 + 0.73 * (1.0 - math.exp(-1.75 * clamped))
    return round(min(0.98, max(0.25, conf)), 3)


def suggest_folders_for_assets(
    conn: sqlite3.Connection,
    *,
    asset_ids: list[int],
    target_library_id: int,
) -> dict[str, Any]:
    """Learn from target_library_id's catalog and suggest folders with event-group consensus."""
    existing_folders, profiles, city_totals = inbox_q.load_main_library_folder_profiles(
        conn, target_library_id
    )
    existing_set = set(existing_folders)
    templates, default_date_tmpl, default_trip_tmpl = _learn_library_templates(profiles)
    home_city = _detect_home_city(city_totals)

    # Person IDF: people concentrated in specific folders are stronger filing signals
    folder_df: Counter[str] = Counter()
    for prof in profiles.values():
        for person in prof.people:
            folder_df[person] += 1
    total_folders = max(1, len(profiles))
    person_idf = {
        person: math.log((total_folders + 1.0) / (df + 0.5)) + 1.0
        for person, df in folder_df.items()
    }

    signals_list = inbox_q.load_assets_for_suggestion(conn, asset_ids)
    if not signals_list:
        return {
            "target_library_id": int(target_library_id),
            "existing_folders": existing_folders,
            "suggestions": [],
        }

    event_groups = _group_signals_into_events(signals_list)
    suggestions_by_asset: dict[int, dict[str, Any]] = {}

    for group in event_groups:
        # Aggregate shoot-level metadata for event consensus
        grp_people: set[str] = set()
        grp_city_counts: Counter[str] = Counter()
        grp_admin1_counts: Counter[str] = Counter()
        grp_country_counts: Counter[str] = Counter()
        grp_tag_counts: Counter[str] = Counter()
        grp_ym_counts: Counter[tuple[int, int]] = Counter()

        for sig in group:
            grp_people.update(sig.people)
            if sig.city_name:
                grp_city_counts[sig.city_name] += 1
            if sig.admin1_name:
                grp_admin1_counts[sig.admin1_name] += 1
            if sig.country_name:
                grp_country_counts[sig.country_name] += 1
            grp_tag_counts.update(sig.tags)
            grp_ym_counts[(sig.captured_year, sig.captured_month)] += 1

        dom_year, dom_month = grp_ym_counts.most_common(1)[0][0]
        dom_city = grp_city_counts.most_common(1)[0][0] if grp_city_counts else None
        dom_admin1 = grp_admin1_counts.most_common(1)[0][0] if grp_admin1_counts else None
        dom_country = grp_country_counts.most_common(1)[0][0] if grp_country_counts else None
        grp_top_tags = {t for t, _ in grp_tag_counts.most_common(15)}

        group_candidates = _score_candidates_for_profile_context(
            year=dom_year,
            month=dom_month,
            people=grp_people,
            city=dom_city,
            admin1=dom_admin1,
            country=dom_country,
            tags=grp_top_tags,
            existing_folders_set=existing_set,
            profiles=profiles,
            templates=templates,
            person_idf=person_idf,
            home_city=home_city,
            default_date_tmpl=default_date_tmpl,
            default_trip_tmpl=default_trip_tmpl,
        )

        # Score each individual asset and blend with shoot-group consensus
        item_candidate_maps: dict[int, dict[str, _CandidateScore]] = {}
        group_consensus_accum: Counter[str] = Counter()

        for sig in group:
            item_cands = _score_candidates_for_profile_context(
                year=sig.captured_year,
                month=sig.captured_month,
                people=set(sig.people),
                city=sig.city_name,
                admin1=sig.admin1_name,
                country=sig.country_name,
                tags=set(sig.tags),
                existing_folders_set=existing_set,
                profiles=profiles,
                templates=templates,
                person_idf=person_idf,
                home_city=home_city,
                default_date_tmpl=default_date_tmpl,
                default_trip_tmpl=default_trip_tmpl,
            )
            item_candidate_maps[sig.asset_id] = item_cands
            for folder_key, cand in item_cands.items():
                group_consensus_accum[folder_key] += cand.score

        group_size = len(group)
        for folder_key, gcand in group_candidates.items():
            avg_item = group_consensus_accum.get(folder_key, 0.0) / max(1, group_size)
            group_consensus_accum[folder_key] = 0.55 * gcand.score + 0.45 * avg_item

        winning_group_folder = (
            group_consensus_accum.most_common(1)[0][0] if group_consensus_accum else None
        )

        for sig in group:
            item_cands = item_candidate_maps[sig.asset_id]
            all_keys = set(item_cands.keys()) | set(group_candidates.keys())
            blended: list[_CandidateScore] = []

            for folder_key in all_keys:
                ic = item_cands.get(folder_key)
                gc = group_candidates.get(folder_key)
                is_new = (
                    ic.is_new_folder
                    if ic is not None
                    else (gc.is_new_folder if gc is not None else folder_key not in existing_set)
                )
                item_score = ic.score if ic is not None else 0.0
                grp_score = group_consensus_accum.get(folder_key, 0.0)

                if group_size > 1:
                    final_score = 0.45 * item_score + 0.55 * grp_score
                    if folder_key == winning_group_folder:
                        final_score += 0.08
                else:
                    final_score = item_score

                if ic is not None and ic.score >= grp_score:
                    reason = ic.reason
                elif gc is not None:
                    reason = (
                        f"Shoot consensus · {gc.reason}"
                        if group_size > 1 and (ic is None or ic.score < gc.score * 0.75)
                        else gc.reason
                    )
                else:
                    reason = ic.reason if ic is not None else "Matches catalog convention"

                blended.append(
                    _CandidateScore(
                        folder=folder_key,
                        is_new_folder=is_new,
                        score=final_score,
                        reason=reason,
                    )
                )

            blended.sort(key=lambda c: (-c.score, c.is_new_folder, c.folder.casefold()))
            top = blended[0]
            alts = [
                {
                    "folder": c.folder,
                    "is_new_folder": c.is_new_folder,
                    "confidence": _score_to_confidence(c.score),
                    "reason": c.reason,
                }
                for c in blended[1:5]
            ]

            suggestions_by_asset[sig.asset_id] = {
                "asset_id": sig.asset_id,
                "suggested_folder": top.folder,
                "is_new_folder": top.is_new_folder,
                "confidence": _score_to_confidence(top.score),
                "reason": top.reason,
                "alternatives": alts,
            }

    # Preserve input order of asset_ids
    ordered_suggestions = [
        suggestions_by_asset[aid]
        for aid in dict.fromkeys(int(a) for a in asset_ids)
        if aid in suggestions_by_asset
    ]
    return {
        "target_library_id": int(target_library_id),
        "existing_folders": existing_folders,
        "suggestions": ordered_suggestions,
    }


def validate_relative_target_folder(target_folder: str) -> str:
    """Validate and normalize a relative target folder path (rejects absolute paths and '..')."""
    if "\x00" in target_folder:
        raise ValueError("Invalid target_folder: null byte not allowed")
    stripped = target_folder.strip()
    if stripped.startswith("/") or stripped.startswith("\\"):
        raise ValueError("Invalid target_folder: absolute paths are not allowed")
    if re.match(r"^[A-Za-z]:", stripped):
        raise ValueError("Invalid target_folder: drive-qualified paths are not allowed")

    normalized = stripped.replace("\\", "/")
    parts: list[str] = []
    for seg in normalized.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            raise ValueError("Invalid target_folder: parent traversal ('..') is not allowed")
        parts.append(seg)
    return "/".join(parts)


def build_normalized_filename(
    *,
    captured_at_utc: str,
    camera_model: str | None,
    camera_make: str | None,
    original_filename: str,
) -> str:
    """Build YYYYMMDD-HHMMSS_<SanitizedCamera>.<ext> filename for optional normalization."""
    dt = _parse_iso_dt(captured_at_utc)
    if dt is not None:
        stamp = dt.strftime("%Y%m%d-%H%M%S")
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")

    raw_camera = (camera_model or camera_make or "Camera").strip()
    sanitized_camera = _SAFE_TOKEN_RE.sub("_", raw_camera).strip("_-") or "Camera"
    sanitized_camera = re.sub(r"_+", "_", sanitized_camera)[:48]

    ext = Path(original_filename).suffix
    return f"{stamp}_{sanitized_camera}{ext}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_collision_safe_destination(
    conn: sqlite3.Connection,
    *,
    target_library_id: int,
    dest_dir: Path,
    norm_folder: str,
    desired_filename: str,
) -> tuple[Path, str, str]:
    """Pick a collision-free (dest_path, rel_path, filename), using stem_02.ext if needed."""
    parsed = Path(desired_filename)
    stem = parsed.stem
    suffix = parsed.suffix

    for index in range(1, 10_000):
        candidate_name = desired_filename if index == 1 else f"{stem}_{index:02d}{suffix}"
        candidate_rel = f"{norm_folder}/{candidate_name}" if norm_folder else candidate_name
        candidate_path = dest_dir / candidate_name
        if not candidate_path.exists() and not inbox_q.rel_path_exists_in_library(
            conn, target_library_id, candidate_rel
        ):
            return candidate_path, candidate_rel, candidate_name

    raise RuntimeError(f"Unable to allocate collision-free filename for {desired_filename}")


@dataclass(slots=True)
class FileInstruction:
    asset_id: int
    target_library_id: int
    target_folder: str
    normalize_filename: bool = False


def file_inbox_assets(
    db: Database,
    instructions: list[FileInstruction],
) -> dict[str, Any]:
    """Atomically move inbox assets to main library folders while preserving full catalog rows."""
    moved_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []

    for inst in instructions:
        try:
            norm_folder = validate_relative_target_folder(inst.target_folder)
        except ValueError as exc:
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": str(exc),
                }
            )
            continue

        with db.read_conn() as rconn:
            ctx = inbox_q.get_asset_filing_context(rconn, inst.asset_id)
            target_lib = inbox_q.get_inbox_library(rconn, inst.target_library_id)

        if ctx is None:
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": f"Asset {inst.asset_id} not found",
                }
            )
            continue

        if str(ctx["status"]) != "active":
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": f"Asset {inst.asset_id} is not active (status={ctx['status']})",
                }
            )
            continue

        if str(ctx["library_role"]) != "inbox":
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": "Source asset does not belong to an inbox library",
                }
            )
            continue

        if target_lib is None:
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": f"Target library {inst.target_library_id} not found",
                }
            )
            continue

        if target_lib["role"] != "main":
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": "Target library must have role='main'",
                }
            )
            continue

        source_root = Path(str(ctx["library_root_path"])).resolve()
        source_path = (source_root / str(ctx["rel_path"])).resolve()
        if not source_path.is_relative_to(source_root) or not source_path.is_file():
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": f"Source file missing or outside inbox root: {ctx['rel_path']}",
                }
            )
            continue

        target_root = Path(str(target_lib["root_path"])).resolve()
        dest_dir = (target_root / norm_folder).resolve() if norm_folder else target_root
        if dest_dir != target_root and not dest_dir.is_relative_to(target_root):
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": "Target folder escapes target library root",
                }
            )
            continue

        desired_name = (
            build_normalized_filename(
                captured_at_utc=str(ctx["captured_at_utc"]),
                camera_model=ctx["camera_model"],
                camera_make=ctx["camera_make"],
                original_filename=str(ctx["filename"]),
            )
            if inst.normalize_filename
            else str(ctx["filename"])
        )

        tmp_path: Path | None = None
        dest_path: Path | None = None
        try:
            src_sha256 = _sha256_file(source_path)
            dest_dir.mkdir(parents=True, exist_ok=True)

            with db.read_conn() as rconn:
                dest_path, new_rel_path, final_name = _resolve_collision_safe_destination(
                    rconn,
                    target_library_id=inst.target_library_id,
                    dest_dir=dest_dir,
                    norm_folder=norm_folder,
                    desired_filename=desired_name,
                )

            if not dest_path.resolve().is_relative_to(target_root):
                raise ValueError("Destination path escapes target library root")

            tmp_name = f".mirrormere_tmp_{inst.asset_id}_{secrets.token_hex(6)}.tmp"
            tmp_path = dest_dir / tmp_name

            shutil.copy2(source_path, tmp_path)
            copied_sha256 = _sha256_file(tmp_path)
            if copied_sha256 != src_sha256:
                raise OSError("SHA-256 verification mismatch after copy")

            if dest_path.exists():
                raise FileExistsError(f"Destination appeared concurrently: {dest_path}")

            os.replace(tmp_path, dest_path)
            tmp_path = None

            stat = dest_path.stat()
            final_parsed = Path(final_name)
            final_stem = final_parsed.stem
            final_ext = final_parsed.suffix.lstrip(".").lower()

            with db.write_tx() as wconn:
                inbox_q.update_asset_in_place_after_move(
                    wconn,
                    asset_id=inst.asset_id,
                    source_library_id=int(ctx["library_id"]),
                    source_rel_path=str(ctx["rel_path"]),
                    target_library_id=inst.target_library_id,
                    new_rel_path=new_rel_path,
                    new_dir_path=norm_folder,
                    new_filename=final_name,
                    new_stem=final_stem,
                    new_ext=final_ext,
                    file_size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    ctime_ns=stat.st_ctime_ns,
                    dev_id=stat.st_dev,
                    inode=stat.st_ino,
                    sha256=src_sha256,
                )

            # Remove source only after verified copy + atomic replace + DB commit succeeded.
            source_path.unlink()
            moved_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "moved",
                    "target_rel_path": new_rel_path,
                    "error": None,
                }
            )
        except Exception as exc:
            if tmp_path is not None and tmp_path.exists():
                with suppress(OSError):
                    tmp_path.unlink()
            # If DB commit failed after os.replace, clean up the copied file while source is intact
            if dest_path is not None and dest_path.exists() and source_path.exists():
                with suppress(OSError):
                    dest_path.unlink()
            failed_count += 1
            results.append(
                {
                    "asset_id": int(inst.asset_id),
                    "status": "failed",
                    "target_rel_path": None,
                    "error": str(exc),
                }
            )

    if moved_count > 0:
        folders_q.clear_folder_tree_cache()

    return {
        "moved_count": moved_count,
        "failed_count": failed_count,
        "results": results,
    }


def _default_xdg_trash_dir() -> Path:
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        return Path(xdg_data).expanduser() / "Trash"
    return Path.home() / ".local" / "share" / "Trash"


def move_file_to_freedesktop_trash(source_path: Path, trash_dir: Path) -> str:
    """Move a file into a Freedesktop Trash directory (`files/` + `info/*.trashinfo`)."""
    files_dir = trash_dir / "files"
    info_dir = trash_dir / "info"
    files_dir.mkdir(parents=True, exist_ok=True)
    info_dir.mkdir(parents=True, exist_ok=True)

    stem = source_path.stem
    suffix = source_path.suffix
    dest_name = source_path.name
    for idx in range(1, 10_000):
        candidate_name = source_path.name if idx == 1 else f"{stem}.{idx}{suffix}"
        dest_file = files_dir / candidate_name
        info_file = info_dir / f"{candidate_name}.trashinfo"
        if not dest_file.exists() and not info_file.exists():
            dest_name = candidate_name
            break
    else:
        raise RuntimeError(f"Unable to allocate unique trash name for {source_path.name}")

    dest_file = files_dir / dest_name
    info_file = info_dir / f"{dest_name}.trashinfo"

    deletion_date = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    encoded_path = quote(str(source_path.resolve()), safe="/")
    info_content = f"[Trash Info]\nPath={encoded_path}\nDeletionDate={deletion_date}\n"
    info_file.write_text(info_content, encoding="utf-8")

    try:
        shutil.move(str(source_path), str(dest_file))
    except Exception:
        with suppress(OSError):
            info_file.unlink()
        raise

    return str(dest_file)


def _trash_file_xdg(
    source_path: Path,
    *,
    trash_fn: Callable[[Path], str] | None = None,
    trash_dir: Path | None = None,
) -> str:
    """Move a file to OS-native Trash (send2trash -> gio trash -> Freedesktop Trash fallback)."""
    if trash_fn is not None:
        return str(trash_fn(source_path))
    if trash_dir is not None:
        return move_file_to_freedesktop_trash(source_path, trash_dir)

    try:
        from send2trash import send2trash as _send2trash
    except ImportError:
        _send2trash = None

    if _send2trash is not None:
        try:
            _send2trash(str(source_path))
            if sys.platform == "darwin":
                return str(Path.home() / ".Trash" / source_path.name)
            if sys.platform == "win32":
                return f"Recycle Bin/{source_path.name}"
            return str(_default_xdg_trash_dir() / "files" / source_path.name)
        except Exception as exc:
            if not sys.platform.startswith("linux"):
                raise OSError(f"Failed to move {source_path} to OS Trash: {exc}") from exc
            logger.warning(
                "send2trash failed for %s (%s); falling back to gio/Freedesktop Trash",
                source_path,
                exc,
            )

    gio_bin = shutil.which("gio")
    if gio_bin:
        proc = subprocess.run(
            [gio_bin, "trash", "--", str(source_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return str(_default_xdg_trash_dir() / "files" / source_path.name)

    return move_file_to_freedesktop_trash(source_path, _default_xdg_trash_dir())


move_file_to_os_trash = _trash_file_xdg


def trash_inbox_assets(
    db: Database,
    asset_ids: list[int],
    *,
    trash_fn: Callable[[Path], str] | None = None,
    trash_dir: Path | None = None,
) -> dict[str, Any]:
    """Safely move inbox-only assets to XDG Trash, mark inactive, and log filing history."""
    trashed_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []

    for aid in dict.fromkeys(int(a) for a in asset_ids):
        with db.read_conn() as rconn:
            ctx = inbox_q.get_asset_filing_context(rconn, aid)

        if ctx is None:
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "trash_path": None,
                    "error": f"Asset {aid} not found",
                }
            )
            continue

        if str(ctx["library_role"]) != "inbox":
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "trash_path": None,
                    "error": "Refusing to trash asset outside an inbox library",
                }
            )
            continue

        source_root = Path(str(ctx["library_root_path"])).resolve()
        source_path = (source_root / str(ctx["rel_path"])).resolve()
        if not source_path.is_relative_to(source_root):
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "trash_path": None,
                    "error": "Asset path escapes inbox library root",
                }
            )
            continue

        try:
            if source_path.exists():
                trash_path = _trash_file_xdg(
                    source_path,
                    trash_fn=trash_fn,
                    trash_dir=trash_dir,
                )
            else:
                trash_path = ""

            with db.write_tx() as wconn:
                inbox_q.mark_asset_trashed(
                    wconn,
                    asset_id=aid,
                    source_library_id=int(ctx["library_id"]),
                    source_rel_path=str(ctx["rel_path"]),
                    trash_path=trash_path,
                )

            trashed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "trashed",
                    "trash_path": trash_path or None,
                    "error": None,
                }
            )
        except Exception as exc:
            failed_count += 1
            results.append(
                {
                    "asset_id": aid,
                    "status": "failed",
                    "trash_path": None,
                    "error": str(exc),
                }
            )

    if trashed_count > 0:
        folders_q.clear_folder_tree_cache()

    return {
        "trashed_count": trashed_count,
        "failed_count": failed_count,
        "results": results,
    }
