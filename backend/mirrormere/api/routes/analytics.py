"""First-party analytics beacons, Umami-style admin queries, CSV export, and maintenance routes."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field

from mirrormere import auth as auth_core
from mirrormere.api.security import extract_request_client_ip
from mirrormere.db.connection import Database
from mirrormere.db.queries import analytics as analytics_q
from mirrormere.db.queries import sharing as sharing_q

router = APIRouter(tags=["analytics"])

_PUBLIC_BEACON_ALLOWED_EVENTS = frozenset(
    {
        "page_view",
        "engagement",
        "outbound_click",
        "feature_click",
        "lightbox_open",
        "photo_download",
        "zip_download",
        "share_click",
    }
)

_APP_BEACON_ALLOWED_EVENTS = frozenset(
    {
        "view_change",
        "page_view",
        "engagement",
        "search",
        "edit_save",
        "commit_to_file",
        "export",
        "ai_denoise",
        "sd_import",
        "auto_enhance",
        "print_curator",
        "book_export",
        "calendar_export",
        "share_create",
        "mobile_upload",
        "share_click",
        "outbound_click",
    }
)

_MAX_BEACON_BODY_BYTES = 2048
_BEACON_RATE_WINDOW_SEC = 60.0
_BEACON_RATE_MAX_PER_IP = 90
_BEACON_RATE_MAX_IPS = 4096

_rate_lock = threading.Lock()
_rate_buckets: OrderedDict[str, list[float]] = OrderedDict()


def _check_public_beacon_rate_limit(client_ip: str) -> bool:
    """Bounded in-memory sliding-window rate limiter for unauthenticated beacons."""
    now = time.monotonic()
    cutoff = now - _BEACON_RATE_WINDOW_SEC
    with _rate_lock:
        timestamps = _rate_buckets.get(client_ip)
        timestamps = [] if timestamps is None else [t for t in timestamps if t >= cutoff]
        if len(timestamps) >= _BEACON_RATE_MAX_PER_IP:
            _rate_buckets[client_ip] = timestamps
            _rate_buckets.move_to_end(client_ip)
            return False
        timestamps.append(now)
        _rate_buckets[client_ip] = timestamps
        _rate_buckets.move_to_end(client_ip)
        while len(_rate_buckets) > _BEACON_RATE_MAX_IPS:
            _rate_buckets.popitem(last=False)
        return True


def _resolve_own_hosts(request: Request) -> frozenset[str]:
    hosts: set[str] = {"localhost", "127.0.0.1", "testserver"}
    raw_host = request.headers.get("host", "")
    if raw_host:
        hosts.add(raw_host.split(":", 1)[0].strip().lower())
    for env_h in os.environ.get("MIRRORMERE_PUBLIC_HOSTS", "").split(","):
        cleaned = env_h.strip().lower()
        if cleaned:
            hosts.add(cleaned)
    origin = os.environ.get("MIRRORMERE_PUBLIC_ORIGIN", "").strip()
    if origin:
        parsed = urlparse(origin)
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    return frozenset(hosts)


def _detect_request_owner_and_actor(request: Request) -> tuple[bool, str | None]:
    """Return (is_owner, actor_username) without ever failing or throwing."""
    principal = getattr(request.state, "principal", None)
    if principal is not None:
        return True, str(getattr(principal, "username", None) or "owner")

    # For public routes (/about, /s/*), middleware skips auth, so check mm_session cookie softly
    # to accurately flag owner self-views (so they can be filtered out in Analytics!)
    db: Database | None = getattr(request.app.state, "db", None)
    cfg = getattr(request.app.state, "config", None)
    sess_cookie = request.cookies.get(auth_core.SESSION_COOKIE_NAME)
    if sess_cookie and db is not None and cfg is not None:
        with contextlib.suppress(Exception):
            verified = auth_core.verify_session_token(
                db,
                sess_cookie,
                require_mfa_verified=True,
                data_dir=cfg.data_dir,
                use_keyring=bool(getattr(request.app.state, "use_keyring", True)),
            )
            if verified is not None:
                return True, str(verified.username)
    return False, None


def record_request_event(
    request: Request,
    *,
    surface: str,
    event_type: str,
    path: str,
    share_link_id: int | None = None,
    share_token: str | None = None,
    asset_id: int | None = None,
    referrer: str | None = None,
    utm_source: str | None = None,
    utm_medium: str | None = None,
    utm_campaign: str | None = None,
    screen_bucket: str | None = None,
    duration_ms: int | None = None,
    status_code: int | None = None,
    meta: dict[str, Any] | None = None,
    dedup_window_sec: int = 0,
    client_kind_override: str | None = None,
) -> dict[str, Any]:
    """Non-blocking, exception-safe helper for recording first-party analytics from any route."""
    if bool(getattr(request.app.state, "read_only_mode", False)):
        return {"recorded": False, "reason": "read_only", "is_bot": False}
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        return {"recorded": False, "reason": "no_db", "is_bot": False}

    client_ip = extract_request_client_ip(request)
    user_agent = request.headers.get("user-agent")
    cf_country = request.headers.get("cf-ipcountry")
    cf_region = request.headers.get("cf-region") or request.headers.get("cf-region-code")
    cf_city = request.headers.get("cf-ipcity")
    resolved_ref = referrer if referrer is not None else request.headers.get("referer")
    is_owner, actor_username = _detect_request_owner_and_actor(request)
    own_hosts = _resolve_own_hosts(request)

    try:
        with db.write_tx() as wconn:
            if event_type == "engagement" and duration_ms and duration_ms > 0:
                updated = analytics_q.record_engagement_duration(
                    wconn,
                    surface=surface,
                    path=path,
                    client_ip=client_ip,
                    user_agent=user_agent,
                    duration_ms=duration_ms,
                )
                return {"recorded": updated, "is_bot": False}

            return analytics_q.record_analytics_event(
                wconn,
                surface=surface,
                event_type=event_type,
                path=path,
                client_ip=client_ip,
                user_agent=user_agent,
                share_link_id=share_link_id,
                share_token=share_token,
                asset_id=asset_id,
                actor_username=actor_username if surface in ("app", "mobile") else None,
                is_owner=is_owner,
                client_kind_override=client_kind_override,
                referrer=resolved_ref,
                own_hosts=own_hosts,
                utm_source=utm_source,
                utm_medium=utm_medium,
                utm_campaign=utm_campaign,
                cf_country=cf_country,
                cf_region=cf_region,
                cf_city=cf_city,
                screen_bucket=screen_bucket,
                duration_ms=duration_ms,
                status_code=status_code,
                meta=meta,
                dedup_window_sec=dedup_window_sec,
            )
    except Exception:
        return {"recorded": False, "reason": "error", "is_bot": False}


async def parse_small_beacon_json(request: Request) -> dict[str, Any]:
    """Read an optional small JSON beacon payload (<= 2 KB) cleanly; returns {} on empty/invalid."""
    raw = await request.body()
    if not raw or len(raw) > _MAX_BEACON_BODY_BYTES:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


@router.post("/api/public/beacon", status_code=204, include_in_schema=False)
async def public_analytics_beacon(request: Request) -> Response:
    """Privacy-first, cookie-less first-party beacon for /about, /, and public showcase pages."""
    if bool(getattr(request.app.state, "read_only_mode", False)):
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    client_ip = extract_request_client_ip(request)
    if not _check_public_beacon_rate_limit(client_ip):
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    payload = await parse_small_beacon_json(request)
    if not payload:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    raw_surface = str(payload.get("surface") or "about").strip().lower()
    surface = raw_surface if raw_surface in ("about", "share") else "about"
    raw_event = str(payload.get("event_type") or "page_view").strip().lower()
    if raw_event not in _PUBLIC_BEACON_ALLOWED_EVENTS:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    raw_path = str(payload.get("path") or "/about").strip()
    if not raw_path.startswith("/"):
        raw_path = "/" + raw_path
    clean_path = raw_path.split("?", 1)[0].split("#", 1)[0][:200] or "/about"

    share_token = str(payload.get("share_token") or "").strip()[:120] or None
    share_link_id: int | None = None
    if surface == "share" and share_token:
        db: Database = request.app.state.db
        with contextlib.suppress(Exception), db.read_conn() as rconn:
            link = sharing_q.get_shared_link_by_token(rconn, share_token)
            if link is not None:
                share_link_id = int(link["id"])

    raw_asset_id = payload.get("asset_id")
    asset_id = int(raw_asset_id) if isinstance(raw_asset_id, int) and raw_asset_id > 0 else None
    raw_dur = payload.get("duration_ms")
    duration_ms = int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else None

    dedup_sec = 4 if raw_event == "page_view" else (10 if raw_event == "lightbox_open" else 0)
    record_request_event(
        request,
        surface=surface,
        event_type=raw_event,
        path=clean_path,
        share_link_id=share_link_id,
        share_token=share_token,
        asset_id=asset_id,
        referrer=str(payload.get("referrer") or "").strip() or None,
        utm_source=str(payload.get("utm_source") or "").strip() or None,
        utm_medium=str(payload.get("utm_medium") or "").strip() or None,
        utm_campaign=str(payload.get("utm_campaign") or "").strip() or None,
        screen_bucket=str(payload.get("screen_bucket") or "").strip() or None,
        duration_ms=duration_ms,
        meta=meta,
        dedup_window_sec=dedup_sec,
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


class AppAnalyticsEventIn(BaseModel):
    event_type: str = Field(default="view_change", max_length=48)
    path: str = Field(default="app:/timeline", max_length=200)
    surface: str = Field(default="app", max_length=16)
    screen_bucket: str | None = Field(default=None, max_length=16)
    duration_ms: int | None = Field(default=None, ge=0, le=1_800_000)
    asset_id: int | None = Field(default=None, ge=1)
    share_link_id: int | None = Field(default=None, ge=1)
    meta: dict[str, Any] | None = None


@router.post("/api/analytics/event", status_code=204)
def record_app_analytics_event(
    request: Request,
    body: AppAnalyticsEventIn,
) -> Response:
    """Record authenticated Mirrormere SPA / PWA / Android view & feature usage events."""
    if bool(getattr(request.app.state, "read_only_mode", False)):
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    ev = body.event_type.strip().lower()
    if ev not in _APP_BEACON_ALLOWED_EVENTS:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    surface = "mobile" if body.surface == "mobile" else "app"
    path = body.path.strip()[:200] or "app:/timeline"
    if not path.startswith("app:") and not path.startswith("mobile:"):
        path = f"{surface}:{path if path.startswith('/') else '/' + path}"

    dedup = 2 if ev in ("view_change", "page_view") else 0
    record_request_event(
        request,
        surface=surface,
        event_type=ev,
        path=path,
        share_link_id=body.share_link_id,
        asset_id=body.asset_id,
        screen_bucket=body.screen_bucket,
        duration_ms=body.duration_ms,
        meta=body.meta,
        dedup_window_sec=dedup,
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/api/analytics/overview")
def get_analytics_overview_endpoint(
    request: Request,
    range: str = Query(default="30d"),
    surface: str = Query(default="all"),
    include_owner: bool | None = Query(default=None),
    include_bots: bool = Query(default=False),
    share_link_id: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    """Return full Umami-style first-party analytics overview for the chosen scope and window."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        cfg = analytics_q.get_analytics_settings(rconn)
        resolved_include_owner = (
            (not cfg["exclude_owner_default"]) if include_owner is None else bool(include_owner)
        )
        return analytics_q.get_analytics_overview(
            rconn,
            range_key=range,
            surface=surface,
            include_owner=resolved_include_owner,
            include_bots=include_bots,
            share_link_id=share_link_id,
        )


@router.get("/api/analytics/shares/summary")
def get_shares_analytics_summary_endpoint(
    request: Request,
    range: str = Query(default="30d"),
    include_owner: bool | None = Query(default=None),
) -> dict[str, Any]:
    """Return batch per-share KPIs + 14-day sparklines keyed by share_link_id."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        cfg = analytics_q.get_analytics_settings(rconn)
        resolved_include_owner = (
            (not cfg["exclude_owner_default"]) if include_owner is None else bool(include_owner)
        )
        by_id = analytics_q.get_shares_analytics_summary(
            rconn,
            range_key=range,
            include_owner=resolved_include_owner,
        )
    return {
        "range": range,
        "include_owner": resolved_include_owner,
        "shares": {str(k): v for k, v in by_id.items()},
    }


@router.get("/api/analytics/shares/{link_id}")
def get_single_share_analytics_endpoint(
    request: Request,
    link_id: int,
    range: str = Query(default="30d"),
    include_owner: bool | None = Query(default=None),
    include_bots: bool = Query(default=False),
) -> dict[str, Any]:
    """Return deep drill-down analytics for a single shared gallery."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        exists = rconn.execute("SELECT id FROM shared_links WHERE id = ?", (link_id,)).fetchone()
        if exists is None:
            raise HTTPException(status_code=404, detail="Shared link not found")
        cfg = analytics_q.get_analytics_settings(rconn)
        resolved_include_owner = (
            (not cfg["exclude_owner_default"]) if include_owner is None else bool(include_owner)
        )
        return analytics_q.get_analytics_overview(
            rconn,
            range_key=range,
            surface="share",
            include_owner=resolved_include_owner,
            include_bots=include_bots,
            share_link_id=link_id,
        )


@router.get("/api/analytics/export.csv")
def export_analytics_csv_endpoint(
    request: Request,
    range: str = Query(default="30d"),
    surface: str = Query(default="all"),
    include_owner: bool = Query(default=False),
    include_bots: bool = Query(default=False),
    share_link_id: int | None = Query(default=None, ge=1),
) -> PlainTextResponse:
    """Download filtered analytics events as RFC-4180 CSV."""
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        csv_body = analytics_q.export_analytics_csv(
            rconn,
            range_key=range,
            surface=surface,
            include_owner=include_owner,
            include_bots=include_bots,
            share_link_id=share_link_id,
        )
    filename = f"mirrormere-analytics-{surface}-{range}.csv"
    if share_link_id is not None:
        filename = f"mirrormere-share-{share_link_id}-analytics-{range}.csv"
    return PlainTextResponse(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


class AnalyticsSettingsPatch(BaseModel):
    enabled: bool | None = None
    retention_days: int | None = Field(default=None, ge=7, le=3650)
    exclude_owner_default: bool | None = None


@router.get("/api/analytics/settings")
def get_analytics_settings_endpoint(request: Request) -> dict[str, Any]:
    db: Database = request.app.state.db
    with db.read_conn() as rconn:
        return analytics_q.get_analytics_settings(rconn)


@router.patch("/api/analytics/settings")
def patch_analytics_settings_endpoint(
    request: Request,
    body: AnalyticsSettingsPatch,
) -> dict[str, Any]:
    db: Database = request.app.state.db
    with db.write_tx() as wconn:
        return analytics_q.update_analytics_settings(
            wconn,
            enabled=body.enabled,
            retention_days=body.retention_days,
            exclude_owner_default=body.exclude_owner_default,
        )


@router.post("/api/analytics/prune")
def prune_analytics_endpoint(request: Request) -> dict[str, int]:
    """Compact raw events older than retention_days into daily rollups and prune raw rows."""
    db: Database = request.app.state.db
    with db.write_tx() as wconn:
        return analytics_q.compact_and_prune_analytics(wconn)


@router.delete("/api/analytics/events")
def purge_analytics_endpoint(
    request: Request,
    confirm: bool = Query(default=False),
) -> dict[str, int]:
    """Reset all analytics raw events and daily rollups (requires confirm=true)."""
    if not confirm:
        raise HTTPException(status_code=400, detail="Pass confirm=true to clear analytics history")
    db: Database = request.app.state.db
    with db.write_tx() as wconn:
        return analytics_q.purge_all_analytics(wconn)
