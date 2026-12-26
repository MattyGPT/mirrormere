import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, Calendar, Compass, Globe, MapPin, RefreshCw, Share2 } from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, CollectionOut, TripRoutePoint } from '../api/types';
import { StaticGalleryModal } from '../components/StaticGalleryModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import { TripRouteMap } from '../components/TripRouteMap';

interface TripsViewProps {
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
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
    return (
      <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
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
          <div className="flex items-center gap-2.5 shrink-0">
            <span
              data-testid="trip-detail-count"
              className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]"
            >
              {tripTotalCount > tripAssets.length
                ? `${tripAssets.length.toLocaleString()} of ${tripTotalCount.toLocaleString()} photos`
                : `${tripAssets.length.toLocaleString()} photos`}
            </span>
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
          {tripRoutePoints.length > 0 && (
            <TripRouteMap
              points={tripRoutePoints}
              onSelectPoint={(pt) => {
                const idx = tripAssets.findIndex((a) => a.id === pt.asset_id);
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
      <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Compass className="w-4 h-4 text-[var(--mm-accent)]" />
          <h1 className="text-sm font-semibold">Trips</h1>
          <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
            {trips.length}
          </span>
          {notice && <span className="text-xs text-[var(--mm-success)] ml-2">{notice}</span>}
        </div>

        <button
          type="button"
          disabled={detecting}
          onClick={() => void handleDetectTrips()}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${detecting ? 'animate-spin' : ''}`} />
          <span>{detecting ? 'Detecting…' : 'Detect Trips'}</span>
        </button>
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
              locations.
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
            {trips.map((trip) => (
              <div
                key={trip.id}
                data-testid={`trip-card-${trip.id}`}
                onClick={() => void openTrip(trip)}
                className="border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden cursor-pointer transition-colors"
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

                <div className="p-3.5 space-y-1">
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
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
