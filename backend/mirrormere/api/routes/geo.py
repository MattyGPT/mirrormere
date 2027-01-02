"""GPS Tagging, Place/POI Search, Untagged Recommendations & Cloud Geolocation API routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from mirrormere.api.events import EventHub
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import settings as settings_q
from mirrormere.worker.handlers import geo_tagger, gpx_bridge

router = APIRouter(prefix="/api/geo", tags=["geo"])


class GeoSearchItemOut(BaseModel):
    display_name: str
    short_name: str
    subtitle: str = ""
    lat: float
    lon: float
    country_code: str | None = None
    country_name: str | None = None
    admin1_name: str | None = None
    city_name: str | None = None
    landmark_name: str | None = None
    category: str | None = None
    source: str = "geonames"


class GeoSearchResponse(BaseModel):
    query: str
    online_used: bool = False
    items: list[GeoSearchItemOut] = Field(default_factory=list)


class GeoReverseResponse(BaseModel):
    lat: float
    lon: float
    country_code: str | None = None
    country_name: str | None = None
    admin1_name: str | None = None
    city_name: str | None = None
    neighborhood_or_landmark: str | None = None
    display_path: str
    place_name: str
    source: str = "geonames"


class RecentLocationOut(BaseModel):
    label: str
    display_path: str
    lat: float
    lon: float
    country_code: str | None = None
    city_name: str | None = None
    used_at: str | None = None


class GeoRecentResponse(BaseModel):
    items: list[RecentLocationOut] = Field(default_factory=list)


class GeoTagRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=500)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    altitude: float | None = None
    place_name: str | None = Field(default=None, max_length=200)
    write_exif: bool = True
    raw_mode: Literal["sidecar_xmp", "in_place"] = "sidecar_xmp"
    background: bool = False


class GeoTagItemResultOut(BaseModel):
    asset_id: int
    status: Literal["tagged", "failed"]
    exif_written: bool = False
    wrote_sidecar: bool = False
    target_path: str | None = None
    error: str | None = None


class GeoTagResponse(BaseModel):
    tagged_count: int
    exif_written_count: int
    exif_queued_count: int = 0
    sidecar_written_count: int
    failed_count: int
    display_path: str
    lat: float
    lon: float
    results: list[GeoTagItemResultOut] = Field(default_factory=list)


class GeoClearRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=500)
    write_exif: bool = True
    raw_mode: Literal["sidecar_xmp", "in_place"] = "sidecar_xmp"


class GeoClearResponse(BaseModel):
    cleared_count: int
    failed_count: int


class GeoEvidenceOut(BaseModel):
    asset_id: int
    filename: str
    micro_url: str
    camera: str | None = None
    delta_minutes: float | None = None
    similarity: float | None = None


class GeoRecommendationOut(BaseModel):
    lat: float
    lon: float
    place_name: str
    display_path: str
    confidence: float
    signals: list[str] = Field(default_factory=list)
    reason: str
    clues: list[str] = Field(default_factory=list)
    evidence: list[GeoEvidenceOut] = Field(default_factory=list)


class GeoRecommendationsRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=100)
    window_hours: float = Field(default=6.0, ge=0.25, le=48.0)
    clock_offset_minutes: int = Field(default=0, ge=-1440, le=1440)
    include_visual: bool = True


class GeoRecommendationsResponse(BaseModel):
    recommendations: list[GeoRecommendationOut] = Field(default_factory=list)


class UntaggedPreviewOut(BaseModel):
    id: int
    filename: str
    captured_at: str
    micro_url: str
    grid_url: str


class UntaggedGroupOut(BaseModel):
    group_key: str
    capture_day: str
    library_id: int
    dir_path: str
    folder_name: str
    camera_model: str
    photo_count: int
    has_raw_files: bool = False
    first_captured_at: str
    last_captured_at: str
    asset_ids: list[int] = Field(default_factory=list)
    previews: list[UntaggedPreviewOut] = Field(default_factory=list)
    top_recommendation: GeoRecommendationOut | None = None
    recommendations: list[GeoRecommendationOut] = Field(default_factory=list)


class CameraFacetOut(BaseModel):
    camera: str
    count: int


class YearFacetOut(BaseModel):
    year: int
    count: int


class UntaggedGroupsResponse(BaseModel):
    total_untagged_assets: int
    ignored_count: int = 0
    groups: list[UntaggedGroupOut] = Field(default_factory=list)
    has_more: bool = False
    next_offset: int | None = None
    cameras: list[CameraFacetOut] = Field(default_factory=list)
    years: list[YearFacetOut] = Field(default_factory=list)


class GeoIgnoreRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=500)


class GeoIgnoreResponse(BaseModel):
    count: int


class ExifQueueStatusOut(BaseModel):
    active: bool = False
    total: int = 0
    done: int = 0
    failed: int = 0
    remaining: int = 0
    label: str = ""
    last_error: str | None = None


class CloudGeoEstimateRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=20)


class CloudGeoEstimateResponse(BaseModel):
    provider: str
    model_id: str
    sample_asset_ids: list[int]
    image_count: int
    max_long_edge_px: int
    estimated_cost_usd: float
    offline_mode: bool
    privacy_note: str


class CloudGeoRecommendRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=20)
    confirm: bool = False


class CloudGeoRecommendResponse(BaseModel):
    found: bool
    provider: str
    model_id: str
    estimated_cost_usd: float
    latency_ms: int
    reasoning: str
    clues: list[str] = Field(default_factory=list)
    recommendation: GeoRecommendationOut | None = None


class DateSuggestionOut(BaseModel):
    captured_at: str
    label: str
    source: str
    count: int = 0


class DateSuggestionsRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=100)


class DateSuggestionsResponse(BaseModel):
    suggestions: list[DateSuggestionOut] = Field(default_factory=list)
    folder_year: int | None = None


class UpdateCaptureDateRequest(BaseModel):
    asset_ids: list[int] = Field(min_length=1, max_length=500)
    captured_at: str | None = Field(default=None, min_length=4, max_length=64)
    mode: Literal["set", "shift"] = "set"
    shift_amount: int = 0
    shift_unit: Literal["years", "months", "days", "hours", "minutes"] = "hours"
    preserve_time: bool = False
    precision: Literal["year", "month", "day", "time"] = "time"
    write_exif: bool = True
    raw_mode: Literal["sidecar_xmp", "in_place"] = "sidecar_xmp"
    sync_file_mtime: bool = True
    background: bool = False


class UpdateCaptureDateItemOut(BaseModel):
    asset_id: int
    status: Literal["updated", "failed"]
    exif_written: bool = False
    error: str | None = None


class UpdateCaptureDateResponse(BaseModel):
    updated_count: int
    exif_written_count: int
    exif_queued_count: int = 0
    failed_count: int
    captured_at: str
    results: list[UpdateCaptureDateItemOut] = Field(default_factory=list)


class SavedPlaceOut(BaseModel):
    id: str
    name: str
    address: str | None = None
    lat: float
    lon: float
    radius_m: float = 250.0
    is_home: bool = False
    display_path: str = ""


class SavedPlacesListResponse(BaseModel):
    items: list[SavedPlaceOut] = Field(default_factory=list)


class UpsertSavedPlaceRequest(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    address: str | None = Field(default=None, max_length=240)
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    radius_m: float = Field(default=250.0, ge=25.0, le=10000.0)
    is_home: bool = False
    apply_to_existing: bool = True


class UpsertSavedPlaceResponse(BaseModel):
    place: SavedPlaceOut
    items: list[SavedPlaceOut] = Field(default_factory=list)
    relabeled_count: int = 0


class GpxBridgeMatchOut(BaseModel):
    asset_id: int
    filename: str
    captured_at: str
    camera_model: str | None = None
    matched_lat: float
    matched_lon: float
    gap_seconds: float
    reference_asset_id: int | None = None
    source: str
    display_path: str | None = None
    place_name: str | None = None


class GpxImportRequest(BaseModel):
    gpx_xml: str = Field(min_length=1, max_length=25_000_000)
    asset_ids: list[int] | None = None
    max_gap_seconds: int = Field(default=1800, ge=1, le=86400)
    clock_offset_seconds: int = Field(default=0, ge=-86400, le=86400)
    apply: bool = False


class GpxImportResponse(BaseModel):
    track_point_count: int
    track_start_utc: str | None = None
    track_end_utc: str | None = None
    matched_count: int
    applied_count: int
    applied: bool
    source: str = "gpx_bridge"
    matches: list[GpxBridgeMatchOut] = Field(default_factory=list)


class CameraGpsBridgeRequest(BaseModel):
    max_gap_seconds: int = Field(default=1800, ge=1, le=86400)
    clock_offset_seconds: int = Field(default=0, ge=-86400, le=86400)
    library_id: int | None = None
    apply: bool = False


class CameraGpsBridgeResponse(BaseModel):
    reference_point_count: int
    matched_count: int
    applied_count: int
    applied: bool
    source: str = "phone_bridge"
    matches: list[GpxBridgeMatchOut] = Field(default_factory=list)


def _is_offline(db: Database) -> bool:
    with db.read_conn() as conn:
        return (settings_q.get_setting(conn, "offline_mode", "false") or "false").lower() == "true"


def _resolve_geonames_path(request: Request) -> Any:
    explicit = getattr(request.app.state, "geonames_db_path", None)
    if explicit is not None:
        return explicit
    config: BootstrapConfig | None = getattr(request.app.state, "config", None)
    return config.geonames_db_path if config is not None else None


def _get_exif_queue(request: Request) -> geo_tagger.BackgroundExifQueue:
    q = getattr(request.app.state, "geo_exif_queue", None)
    if q is None:
        hub: EventHub | None = getattr(request.app.state, "event_hub", None)
        q = geo_tagger.BackgroundExifQueue(publish_fn=hub.publish if hub is not None else None)
        request.app.state.geo_exif_queue = q
    return q


_ESRI_TILE_SERVICES: dict[str, tuple[str, str, str]] = {
    "dark": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
        "jpg",
        "image/jpeg",
    ),
    "dark_labels": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}",
        "png",
        "image/png",
    ),
    "streets": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
        "jpg",
        "image/jpeg",
    ),
    "satellite": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "jpg",
        "image/jpeg",
    ),
    "satellite_labels": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}",
        "png",
        "image/png",
    ),
    "terrain": (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
        "jpg",
        "image/jpeg",
    ),
}


@router.get("/tiles/{style}/{z}/{x}/{y}")
async def geo_tile_proxy_endpoint(
    request: Request,
    style: str,
    z: int,
    x: int,
    y: int,
) -> Response:
    """Serve Esri ArcGIS basemap tiles through a local disk cache (zero localhost/Referer blocks)."""
    spec = _ESRI_TILE_SERVICES.get(style)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"Unknown map style: {style}")
    if not (0 <= z <= 19) or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        raise HTTPException(status_code=400, detail="Tile coordinates out of bounds")

    url_tpl, ext, default_ct = spec
    config: BootstrapConfig | None = getattr(request.app.state, "config", None)
    cache_path: Path | None = None
    if config is not None:
        cache_path = config.cache_dir / "map_tiles" / style / str(z) / str(x) / f"{y}.{ext}"
        if cache_path.is_file():
            return Response(
                content=cache_path.read_bytes(),
                media_type=default_ct,
                headers={"Cache-Control": "public, max-age=2592000"},
            )

    db: Database = request.app.state.db
    if _is_offline(db):
        raise HTTPException(status_code=503, detail="Offline mode enabled and tile not cached")

    tile_url = url_tpl.format(z=z, x=x, y=y)
    client: httpx.AsyncClient | None = getattr(request.app.state, "geo_tile_async_client", None)
    if client is None:
        client = httpx.AsyncClient(
            timeout=6.0,
            follow_redirects=True,
            headers={"User-Agent": "Mirrormere/1.0"},
        )
        request.app.state.geo_tile_async_client = client

    try:
        upstream = await client.get(tile_url)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Tile fetch failed: {exc}") from exc

    if upstream.status_code != 200 or not upstream.content:
        raise HTTPException(status_code=upstream.status_code if upstream.status_code >= 400 else 502)

    ct = upstream.headers.get("content-type", default_ct).split(";")[0].strip() or default_ct
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_path.with_suffix(f".{ext}.tmp")
            tmp_path.write_bytes(upstream.content)
            tmp_path.replace(cache_path)
        except OSError:
            pass

    return Response(
        content=upstream.content,
        media_type=ct,
        headers={"Cache-Control": "public, max-age=2592000"},
    )


@router.get("/search", response_model=GeoSearchResponse)
async def geo_search_endpoint(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
    online: Annotated[bool, Query()] = True,
    lat: Annotated[float | None, Query(ge=-90.0, le=90.0)] = None,
    lon: Annotated[float | None, Query(ge=-180.0, le=180.0)] = None,
) -> GeoSearchResponse:
    """Search addresses, POIs, landmarks, and cities (Photon/Nominatim + offline GeoNames)."""
    db: Database = request.app.state.db
    allow_online = online and not _is_offline(db)
    http_client = getattr(request.app.state, "geo_http_client", None)
    items, online_used = await asyncio.to_thread(
        geo_tagger.search_locations,
        q,
        geonames_db_path=_resolve_geonames_path(request),
        limit=limit,
        allow_online=allow_online,
        bias_lat=lat,
        bias_lon=lon,
        http_client=http_client,
    )
    return GeoSearchResponse(query=q, online_used=online_used, items=items)


@router.get("/reverse", response_model=GeoReverseResponse)
async def geo_reverse_endpoint(
    request: Request,
    lat: Annotated[float, Query(ge=-90.0, le=90.0)],
    lon: Annotated[float, Query(ge=-180.0, le=180.0)],
    online: Annotated[bool, Query()] = True,
) -> GeoReverseResponse:
    """Reverse geocode map coordinates into a human-readable address/place."""
    db: Database = request.app.state.db
    allow_online = online and not _is_offline(db)
    http_client = getattr(request.app.state, "geo_http_client", None)
    data = await asyncio.to_thread(
        geo_tagger.reverse_geocode_coords,
        lat,
        lon,
        geonames_db_path=_resolve_geonames_path(request),
        allow_online=allow_online,
        http_client=http_client,
    )
    return GeoReverseResponse(**data)


@router.get("/recent", response_model=GeoRecentResponse)
def geo_recent_endpoint(request: Request) -> GeoRecentResponse:
    """Return recently applied GPS locations for 1-click re-tagging."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = geo_tagger.list_recent_locations(conn)
    return GeoRecentResponse(items=items)


@router.post("/tag", response_model=GeoTagResponse)
async def geo_tag_endpoint(
    request: Request,
    payload: GeoTagRequest,
) -> GeoTagResponse:
    """Write GPS tags to catalog + R-Tree + FTS5 + file EXIF/XMP (supports instant background EXIF)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    exif_writer_fn = getattr(request.app.state, "geo_exif_writer_fn", None)
    exif_queue = _get_exif_queue(request) if payload.background else None

    result = await asyncio.to_thread(
        geo_tagger.apply_gps_to_assets,
        db,
        asset_ids=payload.asset_ids,
        lat=payload.lat,
        lon=payload.lon,
        altitude=payload.altitude,
        place_name=payload.place_name,
        write_exif=payload.write_exif,
        raw_mode=payload.raw_mode,
        background=payload.background,
        background_queue=exif_queue,
        geonames_db_path=_resolve_geonames_path(request),
        exif_writer_fn=exif_writer_fn,
    )

    for item in result["results"]:
        if item["status"] == "tagged":
            hub.publish(
                "asset_updated",
                {
                    "id": item["asset_id"],
                    "asset_id": item["asset_id"],
                    "location_short": result["display_path"],
                },
            )

    return GeoTagResponse(**result)


@router.post("/clear", response_model=GeoClearResponse)
async def geo_clear_endpoint(
    request: Request,
    payload: GeoClearRequest,
) -> GeoClearResponse:
    """Remove GPS tags from catalog and optionally clear EXIF/XMP."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    exif_writer_fn = getattr(request.app.state, "geo_exif_writer_fn", None)

    result = await asyncio.to_thread(
        geo_tagger.clear_gps_from_assets,
        db,
        asset_ids=payload.asset_ids,
        write_exif=payload.write_exif,
        raw_mode=payload.raw_mode,
        exif_writer_fn=exif_writer_fn,
    )
    for aid in payload.asset_ids:
        hub.publish(
            "asset_updated",
            {"id": int(aid), "asset_id": int(aid), "location_short": None},
        )
    return GeoClearResponse(**result)


@router.get("/untagged-groups", response_model=UntaggedGroupsResponse)
async def geo_untagged_groups_endpoint(
    request: Request,
    library_id: Annotated[int | None, Query()] = None,
    camera: Annotated[str | None, Query()] = None,
    year: Annotated[int | None, Query()] = None,
    folder_query: Annotated[str | None, Query()] = None,
    show_ignored: Annotated[bool, Query()] = False,
    window_hours: Annotated[float, Query(ge=0.25, le=48.0)] = 6.0,
    clock_offset_minutes: Annotated[int, Query(ge=-1440, le=1440)] = 0,
    limit: Annotated[int, Query(ge=1, le=60)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> UntaggedGroupsResponse:
    """Return grouped untagged photos with instant multi-signal local GPS recommendations."""
    db: Database = request.app.state.db
    geonames_path = _resolve_geonames_path(request)

    def _run() -> dict[str, Any]:
        with db.read_conn() as conn:
            return geo_tagger.list_untagged_groups(
                conn,
                geonames_db_path=geonames_path,
                library_id=library_id,
                camera=camera,
                year=year,
                folder_query=folder_query,
                show_ignored=show_ignored,
                window_hours=window_hours,
                clock_offset_minutes=clock_offset_minutes,
                limit=limit,
                offset=offset,
            )

    data = await asyncio.to_thread(_run)
    return UntaggedGroupsResponse(**data)


@router.post("/ignore", response_model=GeoIgnoreResponse)
def geo_ignore_endpoint(request: Request, payload: GeoIgnoreRequest) -> GeoIgnoreResponse:
    """Hide untagged asset(s) from the Needs GPS queue (recoverable anytime)."""
    db: Database = request.app.state.db
    count = geo_tagger.ignore_untagged_assets(db, payload.asset_ids)
    return GeoIgnoreResponse(count=count)


@router.post("/unignore", response_model=GeoIgnoreResponse)
def geo_unignore_endpoint(request: Request, payload: GeoIgnoreRequest) -> GeoIgnoreResponse:
    """Restore ignored untagged asset(s) back into the Needs GPS queue."""
    db: Database = request.app.state.db
    count = geo_tagger.unignore_untagged_assets(db, payload.asset_ids)
    return GeoIgnoreResponse(count=count)


@router.get("/exif-queue", response_model=ExifQueueStatusOut)
def geo_exif_queue_status_endpoint(request: Request) -> ExifQueueStatusOut:
    """Return live status of the background batched ExifTool writer queue."""
    q = _get_exif_queue(request)
    return ExifQueueStatusOut(**q.status())


@router.post("/recommendations", response_model=GeoRecommendationsResponse)
async def geo_recommendations_endpoint(
    request: Request,
    payload: GeoRecommendationsRequest,
) -> GeoRecommendationsResponse:
    """Compute multi-signal local AI GPS recommendations for selected asset(s)."""
    db: Database = request.app.state.db
    geonames_path = _resolve_geonames_path(request)

    def _run() -> dict[str, Any]:
        with db.read_conn() as conn:
            return geo_tagger.recommend_gps_for_assets(
                conn,
                asset_ids=payload.asset_ids,
                geonames_db_path=geonames_path,
                window_hours=payload.window_hours,
                clock_offset_minutes=payload.clock_offset_minutes,
                include_visual=payload.include_visual,
            )

    data = await asyncio.to_thread(_run)
    return GeoRecommendationsResponse(recommendations=data["recommendations"])


@router.post("/cloud-estimate", response_model=CloudGeoEstimateResponse)
def geo_cloud_estimate_endpoint(
    request: Request,
    payload: CloudGeoEstimateRequest,
) -> CloudGeoEstimateResponse:
    """Return upfront cost & privacy disclosure before running Cloud AI Geolocation."""
    db: Database = request.app.state.db
    data = geo_tagger.estimate_cloud_geo_recommendation(db, asset_ids=payload.asset_ids)
    return CloudGeoEstimateResponse(**data)


@router.post("/cloud-recommend", response_model=CloudGeoRecommendResponse)
async def geo_cloud_recommend_endpoint(
    request: Request,
    payload: CloudGeoRecommendRequest,
) -> CloudGeoRecommendResponse:
    """Run opt-in Cloud AI Geolocation (requires confirm=true) and return proposed pin + reasoning."""
    if not payload.confirm:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirm=true is required to invoke Cloud AI geolocation",
        )

    db: Database = request.app.state.db
    config: BootstrapConfig = request.app.state.config
    use_keyring: bool = getattr(request.app.state, "use_keyring", True)
    transport = getattr(request.app.state, "cloud_transport", None)
    http_client = getattr(request.app.state, "geo_http_client", None)

    try:
        data = await asyncio.to_thread(
            geo_tagger.run_cloud_geo_recommendation,
            db,
            config,
            asset_ids=payload.asset_ids,
            geonames_db_path=_resolve_geonames_path(request),
            use_keyring=use_keyring,
            transport=transport,
            http_client=http_client,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cloud AI geolocation failed: {exc}") from exc

    return CloudGeoRecommendResponse(**data)


@router.post("/date-suggestions", response_model=DateSuggestionsResponse)
def geo_date_suggestions_endpoint(
    request: Request,
    payload: DateSuggestionsRequest,
) -> DateSuggestionsResponse:
    """Suggest capture dates based on sibling photos in the same folder or folder year."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        data = geo_tagger.suggest_capture_date_for_assets(conn, asset_ids=payload.asset_ids)
    return DateSuggestionsResponse(**data)


@router.post("/date", response_model=UpdateCaptureDateResponse)
async def geo_update_date_endpoint(
    request: Request,
    payload: UpdateCaptureDateRequest,
) -> UpdateCaptureDateResponse:
    """Update capture date on asset(s) (catalog + batched/background EXIF DateTimeOriginal/CreateDate)."""
    db: Database = request.app.state.db
    hub: EventHub = request.app.state.event_hub
    writer_fn = getattr(request.app.state, "geo_date_writer_fn", None)
    exif_queue = _get_exif_queue(request) if payload.background else None
    try:
        result = await asyncio.to_thread(
            geo_tagger.apply_capture_date_to_assets,
            db,
            asset_ids=payload.asset_ids,
            captured_at=payload.captured_at,
            mode=payload.mode,
            shift_amount=payload.shift_amount,
            shift_unit=payload.shift_unit,
            preserve_time=payload.preserve_time,
            precision=payload.precision,
            write_exif=payload.write_exif,
            raw_mode=payload.raw_mode,
            sync_file_mtime=payload.sync_file_mtime,
            background=payload.background,
            background_queue=exif_queue,
            exif_date_writer_fn=writer_fn,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    for item in result["results"]:
        if item["status"] == "updated":
            hub.publish(
                "asset_updated",
                {
                    "id": item["asset_id"],
                    "asset_id": item["asset_id"],
                    "captured_at": result["captured_at"],
                },
            )
    return UpdateCaptureDateResponse(**result)


@router.get("/saved-places", response_model=SavedPlacesListResponse)
def geo_list_saved_places_endpoint(request: Request) -> SavedPlacesListResponse:
    """List user-defined Saved Places (Home, Work, Family, etc.)."""
    db: Database = request.app.state.db
    with db.read_conn() as conn:
        items = geo_tagger.list_saved_places(conn)
    return SavedPlacesListResponse(items=items)


@router.post("/saved-places", response_model=UpsertSavedPlaceResponse)
async def geo_upsert_saved_place_endpoint(
    request: Request,
    payload: UpsertSavedPlaceRequest,
) -> UpsertSavedPlaceResponse:
    """Create or update a Saved Place (e.g. Home) and retroactively relabel matching photos."""
    db: Database = request.app.state.db
    res = await asyncio.to_thread(
        geo_tagger.upsert_saved_place,
        db,
        place_id=payload.id,
        name=payload.name,
        lat=payload.lat,
        lon=payload.lon,
        radius_m=payload.radius_m,
        address=payload.address,
        is_home=payload.is_home,
        apply_to_existing=payload.apply_to_existing,
        geonames_db_path=_resolve_geonames_path(request),
    )
    return UpsertSavedPlaceResponse(
        place=res["place"],
        items=res["places"],
        relabeled_count=res["relabeled_count"],
    )


@router.delete("/saved-places/{place_id}", response_model=SavedPlacesListResponse)
def geo_delete_saved_place_endpoint(
    request: Request,
    place_id: str,
) -> SavedPlacesListResponse:
    """Remove a Saved Place."""
    db: Database = request.app.state.db
    remaining = geo_tagger.delete_saved_place(db, place_id)
    return SavedPlacesListResponse(items=remaining)


@router.post("/import-gpx", response_model=GpxImportResponse)
async def geo_import_gpx_endpoint(
    request: Request,
    payload: GpxImportRequest,
) -> GpxImportResponse:
    """Preview or apply GPS tags by matching photo timestamps against a GPX track."""
    db: Database = request.app.state.db
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)
    try:
        result = await asyncio.to_thread(
            gpx_bridge.match_assets_to_gpx,
            db,
            payload.gpx_xml,
            asset_ids=payload.asset_ids,
            max_gap_seconds=payload.max_gap_seconds,
            clock_offset_seconds=payload.clock_offset_seconds,
            apply=payload.apply,
            geonames_db_path=_resolve_geonames_path(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.apply and hub is not None:
        for item in result["matches"]:
            hub.publish(
                "asset_updated",
                {
                    "id": item["asset_id"],
                    "asset_id": item["asset_id"],
                    "location_short": item.get("display_path"),
                },
            )
    return GpxImportResponse(**result)


@router.post("/bridge-camera-gps", response_model=CameraGpsBridgeResponse)
async def geo_bridge_camera_gps_endpoint(
    request: Request,
    payload: CameraGpsBridgeRequest,
) -> CameraGpsBridgeResponse:
    """Preview or apply camera-to-phone GPS bridging for untagged mirrorless/DSLR shots."""
    db: Database = request.app.state.db
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)
    try:
        result = await asyncio.to_thread(
            gpx_bridge.bridge_camera_gps_from_phone,
            db,
            max_gap_seconds=payload.max_gap_seconds,
            clock_offset_seconds=payload.clock_offset_seconds,
            library_id=payload.library_id,
            apply=payload.apply,
            geonames_db_path=_resolve_geonames_path(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.apply and hub is not None:
        for item in result["matches"]:
            hub.publish(
                "asset_updated",
                {
                    "id": item["asset_id"],
                    "asset_id": item["asset_id"],
                    "location_short": item.get("display_path"),
                },
            )
    return CameraGpsBridgeResponse(**result)
