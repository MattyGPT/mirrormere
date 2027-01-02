import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  Calendar,
  Camera,
  Check,
  Compass,
  Copy,
  ExternalLink,
  Globe,
  Loader2,
  MapPin,
  RefreshCw,
  Share2,
  Smartphone,
  Upload,
  X,
} from 'lucide-react';
import { apiClient, apiRequest } from '../api/client';
import type { AssetSummary, CollectionOut, TripRoutePoint } from '../api/types';
import { StaticGalleryModal } from '../components/StaticGalleryModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import { TripRouteMap } from '../components/TripRouteMap';

interface TripsViewProps {
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
}

interface GpxBridgeMatch {
  asset_id: number;
  filename: string;
  captured_at: string;
  camera_model?: string | null;
  matched_lat: number;
  matched_lon: number;
  gap_seconds: number;
  reference_asset_id?: number | null;
  source: string;
  display_path?: string | null;
  place_name?: string | null;
}

interface GpxImportResponse {
  track_point_count: number;
  track_start_utc?: string | null;
  track_end_utc?: string | null;
  matched_count: number;
  applied_count: number;
  applied: boolean;
  source: string;
  matches: GpxBridgeMatch[];
}

interface CameraGpsBridgeResponse {
  reference_point_count: number;
  matched_count: number;
  applied_count: number;
  applied: boolean;
  source: string;
  matches: GpxBridgeMatch[];
}

interface TripPublishShareResponse {
  share_link_id: number;
  slug: string;
  url: string;
  asset_count: number;
  title: string;
}

function formatDateSpan(start?: string | null, end?: string | null): string {
  if (!start && !end) return 'Dates unavailable';
  const fmt = (iso: string) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      timeZone: 'UTC',
    });
  };
  if (start && end) {
    const s = fmt(start);
    const e = fmt(end);
    return s === e ? s : `${s} – ${e}`;
  }
  return fmt((start ?? end)!);
}

function formatOffsetLabel(seconds: number): string {
  if (seconds === 0) return '0 min';
  const sign = seconds > 0 ? '+' : '−';
  const absMin = Math.round(Math.abs(seconds) / 60);
  return `${sign}${absMin} min`;
}

export function TripsView({ onOpenLoupeWithAssets, onShareAssets }: TripsViewProps) {
  const [trips, setTrips] = useState<CollectionOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [detecting, setDetecting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [selectedTrip, setSelectedTrip] = useState<CollectionOut | null>(null);
  const [tripAssets, setTripAssets] = useState<AssetSummary[]>([]);
  const [tripNextCursor, setTripNextCursor] = useState<string | null>(null);
  const [tripTotalCount, setTripTotalCount] = useState<number>(0);
  const [tripRoutePoints, setTripRoutePoints] = useState<TripRoutePoint[]>([]);
  const [loadingTripAssets, setLoadingTripAssets] = useState(false);
  const [loadingMoreTripAssets, setLoadingMoreTripAssets] = useState(false);
  const [galleryModalOpen, setGalleryModalOpen] = useState(false);

  // GPX Track Import modal state
  const [gpxModalOpen, setGpxModalOpen] = useState(false);
  const [gpxFilename, setGpxFilename] = useState<string | null>(null);
  const [gpxXml, setGpxXml] = useState('');
  const [gpxClockOffsetSec, setGpxClockOffsetSec] = useState(0);
  const [gpxMaxGapSec, setGpxMaxGapSec] = useState(1800);
  const [gpxBusy, setGpxBusy] = useState(false);
  const [gpxError, setGpxError] = useState<string | null>(null);
  const [gpxPreview, setGpxPreview] = useState<GpxImportResponse | null>(null);

  // Camera-to-Phone GPS Bridge modal state
  const [bridgeModalOpen, setBridgeModalOpen] = useState(false);
  const [bridgeOffsetSec, setBridgeOffsetSec] = useState(0);
  const [bridgeMaxGapSec, setBridgeMaxGapSec] = useState(1800);
  const [bridgeBusy, setBridgeBusy] = useState(false);
  const [bridgeError, setBridgeError] = useState<string | null>(null);
  const [bridgePreview, setBridgePreview] = useState<CameraGpsBridgeResponse | null>(null);

  // Editorial Share Gallery publishing state per trip card
  const [publishingTripId, setPublishingTripId] = useState<number | null>(null);
  const [publishedShares, setPublishedShares] = useState<Record<number, TripPublishShareResponse>>(
    {},
  );
  const [copiedTripId, setCopiedTripId] = useState<number | null>(null);

  const activeTripIdRef = useRef<number | null>(null);
  const loadMoreRef = useRef<HTMLDivElement | null>(null);

  const loadTrips = async () => {
    setLoading(true);
    try {
      const res = await apiClient.getCollections('trip');
      setTrips(res.items ?? []);
    } catch {
      setTrips([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadTrips();
  }, []);

  const handleDetectTrips = async () => {
    setDetecting(true);
    setNotice(null);
    try {
      const res = await apiClient.detectTrips();
      setTrips(res.trips ?? []);
      setNotice(`Detected ${res.detected_count} trip${res.detected_count === 1 ? '' : 's'} offline`);
    } catch (err) {
      setNotice(`Trip detection failed: ${String(err)}`);
    } finally {
      setDetecting(false);
    }
  };

  const handleGpxFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setGpxFilename(file.name);
    setGpxError(null);
    setGpxPreview(null);
    try {
      const text =
        typeof file.text === 'function'
          ? await file.text()
          : await new Promise<string>((resolve, reject) => {
              const reader = new FileReader();
              reader.onload = () => resolve(String(reader.result ?? ''));
              reader.onerror = () => reject(new Error('Could not read GPX file'));
              reader.readAsText(file);
            });
      setGpxXml(text);
    } catch (err) {
      setGpxError(err instanceof Error ? err.message : String(err));
    }
  };

  const runGpxImport = async (apply: boolean) => {
    if (!gpxXml.trim() || gpxBusy) return;
    setGpxBusy(true);
    setGpxError(null);
    try {
      const res = await apiRequest<GpxImportResponse>('/api/geo/import-gpx', {
        method: 'POST',
        body: JSON.stringify({
          gpx_xml: gpxXml,
          max_gap_seconds: gpxMaxGapSec,
          clock_offset_seconds: gpxClockOffsetSec,
          apply,
        }),
      });
      setGpxPreview(res);
      if (apply) {
        setNotice(
          `GPX applied: geotagged ${res.applied_count} ${res.applied_count === 1 ? 'photo' : 'photos'}`,
        );
        void loadTrips();
      }
    } catch (err) {
      setGpxError(err instanceof Error ? err.message : String(err));
    } finally {
      setGpxBusy(false);
    }
  };

  const runPhoneGpsBridge = useCallback(
    async (apply: boolean, offsetSec = bridgeOffsetSec, maxGapSec = bridgeMaxGapSec) => {
      setBridgeBusy(true);
      setBridgeError(null);
      try {
        const res = await apiRequest<CameraGpsBridgeResponse>('/api/geo/bridge-camera-gps', {
          method: 'POST',
          body: JSON.stringify({
            max_gap_seconds: maxGapSec,
            clock_offset_seconds: offsetSec,
            apply,
          }),
        });
        setBridgePreview(res);
        if (apply) {
          setNotice(
            `Bridged GPS from phone to ${res.applied_count} mirrorless ${res.applied_count === 1 ? 'photo' : 'photos'}`,
          );
          void loadTrips();
        }
      } catch (err) {
        setBridgeError(err instanceof Error ? err.message : String(err));
      } finally {
        setBridgeBusy(false);
      }
    },
    [bridgeOffsetSec, bridgeMaxGapSec],
  );

  const handleOpenPhoneBridge = () => {
    setBridgeModalOpen(true);
    setBridgePreview(null);
    setBridgeError(null);
    void runPhoneGpsBridge(false, bridgeOffsetSec, bridgeMaxGapSec);
  };

  const handlePublishTripShare = async (trip: CollectionOut) => {
    if (publishingTripId !== null) return;
    setPublishingTripId(trip.id);
    setNotice(null);
    try {
      const res = await apiRequest<TripPublishShareResponse>(
        `/api/trips/${encodeURIComponent(String(trip.id))}/publish-share`,
        {
          method: 'POST',
          body: JSON.stringify({
            title: trip.trip_location_label || trip.name,
            subtitle: trip.description ?? undefined,
            theme: 'obsidian',
            allow_downloads: true,
            allow_favorites: true,
          }),
        },
      );
      setPublishedShares((prev) => ({ ...prev, [trip.id]: res }));
      setNotice(`Published editorial share gallery: /s/${res.slug}`);
    } catch (err) {
      setNotice(`Publish failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setPublishingTripId(null);
    }
  };

  const handleCopyShareUrl = async (tripId: number, url: string) => {
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      // ignore clipboard errors in headless environments
    }
    setCopiedTripId(tripId);
    window.setTimeout(() => {
      setCopiedTripId((prev) => (prev === tripId ? null : prev));
    }, 1800);
  };

  const openTrip = useCallback(async (trip: CollectionOut) => {
    activeTripIdRef.current = trip.id;
    setSelectedTrip(trip);
    setLoadingTripAssets(true);
    setTripAssets([]);
    setTripNextCursor(null);
    setTripTotalCount(trip.asset_count);
    setTripRoutePoints([]);
    try {
      const [assetsRes, routeRes] = await Promise.all([
        apiClient.getCollectionAssets(trip.id, { limit: 120 }),
        apiClient.getTripRoute(trip.id).catch(() => null),
      ]);
      if (activeTripIdRef.current !== trip.id) return;
      const items = assetsRes.items ?? [];
      setTripAssets(items);
      setTripNextCursor(assetsRes.next_cursor ?? null);
      setTripTotalCount(assetsRes.total_count ?? items.length);
      setTripRoutePoints(routeRes?.points ?? []);
    } catch {
      if (activeTripIdRef.current !== trip.id) return;
      setTripAssets([]);
      setTripNextCursor(null);
      setTripTotalCount(0);
      setTripRoutePoints([]);
    } finally {
      if (activeTripIdRef.current === trip.id) {
        setLoadingTripAssets(false);
      }
    }
  }, []);

  const loadMoreTripAssets = useCallback(async () => {
    if (!selectedTrip || !tripNextCursor || loadingMoreTripAssets) return;
    const tripId = selectedTrip.id;
    setLoadingMoreTripAssets(true);
    try {
      const res = await apiClient.getCollectionAssets(tripId, {
        cursor: tripNextCursor,
        limit: 120,
      });
      if (activeTripIdRef.current !== tripId) return;
      const incoming = res.items ?? [];
      setTripAssets((prev) => {
        const seen = new Set(prev.map((a) => a.id));
        const unique = incoming.filter((a) => !seen.has(a.id));
        return [...prev, ...unique];
      });
      setTripNextCursor(res.next_cursor ?? null);
      if (typeof res.total_count === 'number') {
        setTripTotalCount(res.total_count);
      }
    } catch {
      // preserve loaded trip assets
    } finally {
      if (activeTripIdRef.current === tripId) {
        setLoadingMoreTripAssets(false);
      }
    }
  }, [selectedTrip, tripNextCursor, loadingMoreTripAssets]);

  useEffect(() => {
    if (!selectedTrip || !tripNextCursor || loadingMoreTripAssets) return;
    if (typeof IntersectionObserver === 'undefined') return;
    const el = loadMoreRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void loadMoreTripAssets();
        }
      },
      { rootMargin: '240px' },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [selectedTrip, tripNextCursor, loadingMoreTripAssets, loadMoreTripAssets]);

  if (selectedTrip) {
    const remainingCount = Math.max(0, tripTotalCount - tripAssets.length);
    const activeShare = publishedShares[selectedTrip.id];
    return (
      <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <header className="shrink-0 min-h-11 px-4 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => {
                activeTripIdRef.current = null;
                setSelectedTrip(null);
              }}
              className="flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Trips</span>
            </button>
            <h1 className="text-sm font-semibold truncate">
              {selectedTrip.trip_location_label || selectedTrip.name}
            </h1>
            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
              {formatDateSpan(selectedTrip.trip_start_utc, selectedTrip.trip_end_utc)}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <span
              data-testid="trip-detail-count"
              className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]"
            >
              {tripTotalCount > tripAssets.length
                ? `${tripAssets.length.toLocaleString()} of ${tripTotalCount.toLocaleString()} photos`
                : `${tripAssets.length.toLocaleString()} photos`}
            </span>
            <button
              type="button"
              data-testid={`trip-detail-publish-share-btn-${selectedTrip.id}`}
              disabled={publishingTripId === selectedTrip.id}
              onClick={() => void handlePublishTripShare(selectedTrip)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-emerald-500/55 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-45 mm-radius"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>
                {publishingTripId === selectedTrip.id
                  ? 'Publishing…'
                  : 'Publish as Editorial Share Gallery'}
              </span>
            </button>
            {onShareAssets && tripAssets.length > 0 && (
              <button
                type="button"
                data-testid="trip-share-btn"
                onClick={() =>
                  onShareAssets(
                    tripAssets.map((a) => a.id),
                    selectedTrip.trip_location_label || selectedTrip.name,
                  )
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
              >
                <Share2 className="w-3.5 h-3.5" />
                <span>Share</span>
              </button>
            )}
            <button
              type="button"
              data-testid="trip-export-gallery-btn"
              onClick={() => setGalleryModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>Export Web Gallery</span>
            </button>
          </div>
        </header>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {activeShare && (
            <div
              data-testid={`trip-share-link-${selectedTrip.id}`}
              className="px-3.5 py-2.5 border border-emerald-500/45 bg-emerald-500/12 text-emerald-200 mm-radius flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <div className="flex items-center gap-2 min-w-0">
                <Check className="w-4 h-4 text-emerald-400 shrink-0" />
                <span className="font-medium">Live Editorial Gallery:</span>
                <a
                  href={activeShare.url}
                  target="_blank"
                  rel="noreferrer"
                  className="font-mono-tabular underline hover:text-white truncate"
                >
                  {activeShare.url}
                </a>
              </div>
              <button
                type="button"
                data-testid={`trip-copy-share-btn-${selectedTrip.id}`}
                onClick={() => void handleCopyShareUrl(selectedTrip.id, activeShare.url)}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-emerald-400/50 bg-emerald-950/60 hover:bg-emerald-900/60 mm-radius shrink-0"
              >
                <Copy className="w-3 h-3" />
                <span>{copiedTripId === selectedTrip.id ? 'Copied!' : 'Copy Link'}</span>
              </button>
            </div>
          )}

          {tripRoutePoints.length > 0 && (
            <TripRouteMap
              points={tripRoutePoints}
              tripAssets={tripAssets}
              onSelectPoint={(pt) => {
                const idx = tripAssets.findIndex((a) => a.id === pt.asset_id);
                if (idx >= 0) {
                  onOpenLoupeWithAssets(tripAssets, idx);
                }
              }}
              onSelectAsset={(assetId) => {
                const idx = tripAssets.findIndex((a) => a.id === assetId);
                if (idx >= 0) {
                  onOpenLoupeWithAssets(tripAssets, idx);
                }
              }}
            />
          )}

          {loadingTripAssets ? (
            <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-8 text-center">
              Loading trip photos…
            </div>
          ) : (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
                {tripAssets.map((asset, idx) => (
                  <div
                    key={asset.id}
                    data-testid={`trip-asset-tile-${asset.id}`}
                    onClick={() => onOpenLoupeWithAssets(tripAssets, idx)}
                    className="relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] cursor-pointer bg-[var(--mm-bg-elevated)]"
                  >
                    {asset.grid_url || asset.micro_url ? (
                      <img
                        src={asset.grid_url || asset.micro_url || ''}
                        alt={asset.filename}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] px-2">
                        {asset.filename}
                      </div>
                    )}
                    {asset.rating > 0 && (
                      <StarRatingBadge
                        rating={asset.rating}
                        testId={`trip-tile-stars-${asset.id}`}
                        className="absolute bottom-1.5 right-1.5 z-10"
                      />
                    )}
                  </div>
                ))}
              </div>

              {tripNextCursor && (
                <div ref={loadMoreRef} className="flex justify-center pt-2 pb-4">
                  <button
                    type="button"
                    data-testid="trip-load-more-btn"
                    disabled={loadingMoreTripAssets}
                    onClick={() => void loadMoreTripAssets()}
                    className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                  >
                    {loadingMoreTripAssets
                      ? 'Loading more photos…'
                      : remainingCount > 0
                        ? `Load More (${remainingCount.toLocaleString()} remaining)`
                        : 'Load More'}
                  </button>
                </div>
              )}
            </>
          )}
        </div>

        <StaticGalleryModal
          open={galleryModalOpen}
          collection={selectedTrip}
          onClose={() => setGalleryModalOpen(false)}
        />
      </div>
    );
  }

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="trips-view"
    >
      <header className="shrink-0 min-h-11 px-4 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2 min-w-0">
          <Compass className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
          <h1 className="text-sm font-semibold">Trips</h1>
          <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
            {trips.length}
          </span>
          {notice && (
            <span
              data-testid="trips-notice"
              className="text-xs text-[var(--mm-success)] ml-2 truncate"
            >
              {notice}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="trips-import-gpx-btn"
            onClick={() => {
              setGpxModalOpen(true);
              setGpxError(null);
            }}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
          >
            <Upload className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>Import GPX Track</span>
          </button>

          <button
            type="button"
            data-testid="trips-bridge-phone-gps-btn"
            onClick={handleOpenPhoneBridge}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
          >
            <Smartphone className="w-3.5 h-3.5" />
            <span>Bridge Mirrorless GPS from Phone</span>
          </button>

          <button
            type="button"
            disabled={detecting}
            onClick={() => void handleDetectTrips()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${detecting ? 'animate-spin' : ''}`} />
            <span>{detecting ? 'Detecting…' : 'Detect Trips'}</span>
          </button>
        </div>
      </header>

      <div className="flex-1 overflow-y-auto p-4">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading trips…
          </div>
        ) : trips.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <p className="text-sm font-medium">No trips detected yet</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Mirrormere automatically groups your travel photos offline using photo dates and
              locations. Import a GPX track or bridge mirrorless GPS from your phone first for full
              multi-camera routes.
            </p>
            <button
              type="button"
              onClick={() => void handleDetectTrips()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
            >
              <Compass className="w-3.5 h-3.5" />
              <span>Detect Trips</span>
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {trips.map((trip) => {
              const published = publishedShares[trip.id];
              const isPublishing = publishingTripId === trip.id;
              return (
                <div
                  key={trip.id}
                  data-testid={`trip-card-${trip.id}`}
                  onClick={() => void openTrip(trip)}
                  className="border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden cursor-pointer transition-colors flex flex-col"
                >
                  {/* Cover Collage */}
                  <div className="aspect-[16/9] grid grid-cols-3 gap-0.5 bg-[var(--mm-bg)]">
                    <div className="col-span-2 h-full bg-[var(--mm-bg-elevated)]/60">
                      {trip.cover_urls[0] && (
                        <img src={trip.cover_urls[0]} alt="" className="w-full h-full object-cover" />
                      )}
                    </div>
                    <div className="grid grid-rows-2 gap-0.5 h-full">
                      <div className="bg-[var(--mm-bg-elevated)]/60">
                        {trip.cover_urls[1] && (
                          <img
                            src={trip.cover_urls[1]}
                            alt=""
                            className="w-full h-full object-cover"
                          />
                        )}
                      </div>
                      <div className="bg-[var(--mm-bg-elevated)]/60">
                        {trip.cover_urls[2] && (
                          <img
                            src={trip.cover_urls[2]}
                            alt=""
                            className="w-full h-full object-cover"
                          />
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="p-3.5 space-y-2 flex-1 flex flex-col justify-between">
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5 text-sm font-semibold">
                        <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                        <span className="truncate">{trip.trip_location_label || trip.name}</span>
                      </div>
                      <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                        <span className="inline-flex items-center gap-1">
                          <Calendar className="w-3 h-3" />
                          {formatDateSpan(trip.trip_start_utc, trip.trip_end_utc)}
                        </span>
                        <span>{trip.asset_count.toLocaleString()} photos</span>
                      </div>
                    </div>

                    {/* 1-Click Editorial Share Gallery Action & Live Link */}
                    <div
                      className="pt-2 border-t border-[var(--mm-border)]/60 space-y-1.5"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        data-testid={`trip-publish-share-btn-${trip.id}`}
                        disabled={isPublishing}
                        onClick={() => void handlePublishTripShare(trip)}
                        className="w-full inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-45 mm-radius transition-colors"
                      >
                        {isPublishing ? (
                          <>
                            <Loader2 className="w-3 h-3 animate-spin" />
                            <span>Publishing Gallery…</span>
                          </>
                        ) : (
                          <>
                            <Globe className="w-3 h-3" />
                            <span>Publish as Editorial Share Gallery</span>
                          </>
                        )}
                      </button>

                      {published && (
                        <div
                          data-testid={`trip-share-link-${trip.id}`}
                          className="flex items-center justify-between gap-1.5 px-2 py-1 text-[11px] border border-emerald-500/45 bg-emerald-500/12 text-emerald-200 rounded"
                        >
                          <a
                            href={published.url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1 font-mono-tabular truncate hover:underline"
                          >
                            <ExternalLink className="w-3 h-3 shrink-0" />
                            <span className="truncate">{published.url}</span>
                          </a>
                          <button
                            type="button"
                            data-testid={`trip-copy-share-btn-${trip.id}`}
                            onClick={() => void handleCopyShareUrl(trip.id, published.url)}
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium border border-emerald-400/50 bg-emerald-950/60 hover:bg-emerald-900/60 rounded shrink-0"
                          >
                            <Copy className="w-2.5 h-2.5" />
                            <span>{copiedTripId === trip.id ? 'Copied!' : 'Copy'}</span>
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Import GPX Track Modal */}
      {gpxModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-xs p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Import GPX Track"
          data-testid="gpx-import-modal"
          onClick={() => setGpxModalOpen(false)}
        >
          <div
            className="w-full max-w-2xl max-h-[88vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs text-[var(--mm-fg)]"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="px-4 py-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/80 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Upload className="w-4 h-4 text-[var(--mm-accent)]" />
                <h2 className="text-sm font-semibold">Import GPX Track</h2>
              </div>
              <button
                type="button"
                aria-label="Close Import GPX Track"
                onClick={() => setGpxModalOpen(false)}
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </header>

            <div className="flex-1 overflow-y-auto p-4 space-y-3.5">
              <div className="flex flex-wrap items-center gap-2.5">
                <label className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 cursor-pointer mm-radius">
                  <Upload className="w-3.5 h-3.5" />
                  <span>{gpxFilename ? `Selected: ${gpxFilename}` : 'Choose .gpx File…'}</span>
                  <input
                    type="file"
                    accept=".gpx,application/gpx+xml,text/xml"
                    data-testid="gpx-file-input"
                    onChange={(e) => void handleGpxFileChange(e)}
                    className="hidden"
                  />
                </label>

                <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                  <span>Max Gap:</span>
                  <select
                    value={gpxMaxGapSec}
                    onChange={(e) => setGpxMaxGapSec(Number(e.target.value))}
                    aria-label="Maximum track gap"
                    className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)]"
                  >
                    <option value={900}>15 min</option>
                    <option value={1800}>30 min</option>
                    <option value={3600}>1 hour</option>
                    <option value={7200}>2 hours</option>
                  </select>
                </label>
              </div>

              <label className="block space-y-1">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-[var(--mm-fg-muted)]">
                    Camera Clock Offset (compensate drift between camera &amp; GPS)
                  </span>
                  <span
                    data-testid="gpx-clock-offset-label"
                    className="font-mono-tabular font-semibold text-[var(--mm-accent)]"
                  >
                    {formatOffsetLabel(gpxClockOffsetSec)}
                  </span>
                </div>
                <input
                  type="range"
                  min={-7200}
                  max={7200}
                  step={60}
                  value={gpxClockOffsetSec}
                  onChange={(e) => setGpxClockOffsetSec(Number(e.target.value))}
                  aria-label="GPX Camera Clock Offset"
                  data-testid="gpx-clock-offset-slider"
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="block space-y-1">
                <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  GPX Track XML
                </span>
                <textarea
                  rows={4}
                  value={gpxXml}
                  onChange={(e) => {
                    setGpxXml(e.target.value);
                    setGpxPreview(null);
                  }}
                  placeholder="Select a .gpx file above or paste GPX 1.0/1.1 XML…"
                  data-testid="gpx-xml-textarea"
                  className="w-full p-2 font-mono-tabular text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>

              {gpxError && (
                <div
                  data-testid="gpx-import-error"
                  className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
                >
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                  <span>{gpxError}</span>
                </div>
              )}

              {gpxPreview && (
                <div
                  data-testid="gpx-preview-results"
                  className="space-y-2 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="font-semibold">
                      {gpxPreview.track_point_count} trackpoints · {gpxPreview.matched_count}{' '}
                      matched {gpxPreview.matched_count === 1 ? 'photo' : 'photos'}
                    </span>
                    {gpxPreview.applied && (
                      <span className="px-2 py-0.5 text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-400/50 rounded">
                        Applied to {gpxPreview.applied_count} photos
                      </span>
                    )}
                  </div>
                  {gpxPreview.matches.length === 0 ? (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      No untagged photos fell within the track time window. Try adjusting Clock
                      Offset or Max Gap.
                    </p>
                  ) : (
                    <div className="max-h-48 overflow-y-auto divide-y divide-[var(--mm-border)]/50">
                      {gpxPreview.matches.map((m) => (
                        <div
                          key={m.asset_id}
                          data-testid={`gpx-match-row-${m.asset_id}`}
                          className="py-1.5 flex items-center justify-between gap-2 text-[11px]"
                        >
                          <div className="min-w-0">
                            <div className="font-mono-tabular font-medium truncate">
                              {m.filename}
                            </div>
                            <div className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                              {m.place_name || `${m.matched_lat.toFixed(4)}, ${m.matched_lon.toFixed(4)}`}
                            </div>
                          </div>
                          <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                            {m.matched_lat.toFixed(4)}, {m.matched_lon.toFixed(4)} (±
                            {Math.round(m.gap_seconds)}s)
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>

            <footer className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setGpxModalOpen(false)}
                className="px-3 py-1.5 text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Close
              </button>
              <button
                type="button"
                data-testid="gpx-preview-btn"
                disabled={!gpxXml.trim() || gpxBusy}
                onClick={() => void runGpxImport(false)}
                className="px-3 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 disabled:opacity-40 mm-radius"
              >
                {gpxBusy ? 'Matching…' : 'Preview Matches'}
              </button>
              <button
                type="button"
                data-testid="gpx-apply-btn"
                disabled={!gpxXml.trim() || gpxBusy || (gpxPreview !== null && gpxPreview.matched_count === 0)}
                onClick={() => void runGpxImport(true)}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
              >
                <Check className="w-3.5 h-3.5" />
                <span>
                  {gpxPreview && gpxPreview.matched_count > 0
                    ? `Apply to ${gpxPreview.matched_count} Photos`
                    : 'Apply GPX'}
                </span>
              </button>
            </footer>
          </div>
        </div>
      )}

      {/* Camera-to-Phone Mirrorless GPS Bridge Modal */}
      {bridgeModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-xs p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Bridge Mirrorless GPS from Phone"
          data-testid="phone-gps-bridge-modal"
          onClick={() => setBridgeModalOpen(false)}
        >
          <div
            className="w-full max-w-2xl max-h-[88vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs text-[var(--mm-fg)]"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="px-4 py-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/80 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Smartphone className="w-4 h-4 text-[var(--mm-accent)]" />
                <h2 className="text-sm font-semibold">Bridge Mirrorless GPS from Phone</h2>
              </div>
              <button
                type="button"
                aria-label="Close Bridge Mirrorless GPS"
                onClick={() => setBridgeModalOpen(false)}
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </header>

            <div className="flex-1 overflow-y-auto p-4 space-y-3.5">
              <p className="text-xs text-[var(--mm-fg-muted)]">
                Automatically matches untagged mirrorless &amp; DSLR photos (Sony, Fujifilm, Canon,
                Nikon) against GPS-tagged companion phone photos captured during the same shoot.
              </p>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <label className="block space-y-1">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="text-[var(--mm-fg-muted)]">Camera Clock Offset</span>
                    <span className="font-mono-tabular font-semibold text-[var(--mm-accent)]">
                      {formatOffsetLabel(bridgeOffsetSec)}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={-7200}
                    max={7200}
                    step={60}
                    value={bridgeOffsetSec}
                    onChange={(e) => setBridgeOffsetSec(Number(e.target.value))}
                    aria-label="Phone bridge clock offset"
                    data-testid="phone-bridge-offset-slider"
                    className="w-full accent-[var(--mm-accent)]"
                  />
                </label>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">Max Shoot Window Gap</span>
                  <select
                    value={bridgeMaxGapSec}
                    onChange={(e) => setBridgeMaxGapSec(Number(e.target.value))}
                    aria-label="Phone bridge max gap"
                    className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)]"
                  >
                    <option value={900}>15 minutes</option>
                    <option value={1800}>30 minutes</option>
                    <option value={3600}>1 hour</option>
                    <option value={7200}>2 hours</option>
                  </select>
                </label>
              </div>

              {bridgeError && (
                <div
                  data-testid="phone-bridge-error"
                  className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
                >
                  <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                  <span>{bridgeError}</span>
                </div>
              )}

              {bridgeBusy && !bridgePreview ? (
                <div className="py-8 flex items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
                  <Loader2 className="w-4 h-4 animate-spin text-[var(--mm-accent)]" />
                  <span>Scanning mirrorless shots against GPS phone anchors…</span>
                </div>
              ) : bridgePreview ? (
                <div
                  data-testid="phone-bridge-results"
                  className="space-y-2 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <span className="font-semibold">
                      {bridgePreview.reference_point_count} GPS phone anchors ·{' '}
                      {bridgePreview.matched_count} mirrorless{' '}
                      {bridgePreview.matched_count === 1 ? 'shot' : 'shots'} matched
                    </span>
                    {bridgePreview.applied && (
                      <span className="px-2 py-0.5 text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-400/50 rounded">
                        Applied to {bridgePreview.applied_count} shots
                      </span>
                    )}
                  </div>

                  {bridgePreview.matches.length === 0 ? (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      No untagged camera photos matched existing GPS phone photos within this window.
                    </p>
                  ) : (
                    <div className="max-h-56 overflow-y-auto divide-y divide-[var(--mm-border)]/50">
                      {bridgePreview.matches.map((m) => (
                        <div
                          key={m.asset_id}
                          data-testid={`phone-bridge-match-${m.asset_id}`}
                          className="py-1.5 flex items-center justify-between gap-2 text-[11px]"
                        >
                          <div className="min-w-0">
                            <div className="flex items-center gap-1.5">
                              <Camera className="w-3 h-3 text-[var(--mm-accent)] shrink-0" />
                              <span className="font-mono-tabular font-medium truncate">
                                {m.filename}
                              </span>
                              {m.camera_model && (
                                <span className="px-1.5 py-0.2 text-[9px] border border-[var(--mm-border)] rounded text-[var(--mm-fg-muted)] shrink-0">
                                  {m.camera_model}
                                </span>
                              )}
                            </div>
                            <div className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                              {m.place_name ||
                                `${m.matched_lat.toFixed(4)}, ${m.matched_lon.toFixed(4)}`}{' '}
                              · Ref #{m.reference_asset_id}
                            </div>
                          </div>
                          <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                            ±{Math.round(m.gap_seconds)}s
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : null}
            </div>

            <footer className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setBridgeModalOpen(false)}
                className="px-3 py-1.5 text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Close
              </button>
              <button
                type="button"
                data-testid="phone-bridge-rescan-btn"
                disabled={bridgeBusy}
                onClick={() => void runPhoneGpsBridge(false)}
                className="px-3 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
              >
                Re-scan Preview
              </button>
              <button
                type="button"
                data-testid="phone-bridge-apply-btn"
                disabled={bridgeBusy || !bridgePreview || bridgePreview.matched_count === 0}
                onClick={() => void runPhoneGpsBridge(true)}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
              >
                <Check className="w-3.5 h-3.5" />
                <span>
                  Apply to {bridgePreview?.matched_count ?? 0} Mirrorless Photos
                </span>
              </button>
            </footer>
          </div>
        </div>
      )}
    </div>
  );
}
