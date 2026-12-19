import { useEffect, useState } from 'react';
import { ArrowLeft, Calendar, Compass, Globe, MapPin, RefreshCw } from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, CollectionOut, TripRoutePoint } from '../api/types';
import { StaticGalleryModal } from '../components/StaticGalleryModal';
import { TripRouteMap } from '../components/TripRouteMap';

interface TripsViewProps {
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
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

export function TripsView({ onOpenLoupeWithAssets }: TripsViewProps) {
  const [trips, setTrips] = useState<CollectionOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [detecting, setDetecting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [selectedTrip, setSelectedTrip] = useState<CollectionOut | null>(null);
  const [tripAssets, setTripAssets] = useState<AssetSummary[]>([]);
  const [tripRoutePoints, setTripRoutePoints] = useState<TripRoutePoint[]>([]);
  const [loadingTripAssets, setLoadingTripAssets] = useState(false);
  const [galleryModalOpen, setGalleryModalOpen] = useState(false);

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

  const openTrip = async (trip: CollectionOut) => {
    setSelectedTrip(trip);
    setLoadingTripAssets(true);
    setTripRoutePoints([]);
    try {
      const [assetsRes, routeRes] = await Promise.all([
        apiClient.getCollectionAssets(trip.id, { limit: 120 }),
        apiClient.getTripRoute(trip.id).catch(() => null),
      ]);
      setTripAssets(assetsRes.items ?? []);
      setTripRoutePoints(routeRes?.points ?? []);
    } catch {
      setTripAssets([]);
      setTripRoutePoints([]);
    } finally {
      setLoadingTripAssets(false);
    }
  };

  if (selectedTrip) {
    return (
      <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setSelectedTrip(null)}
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
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {tripAssets.length} photos
            </span>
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
            <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
              {tripAssets.map((asset, idx) => (
                <div
                  key={asset.id}
                  onClick={() => onOpenLoupeWithAssets(tripAssets, idx)}
                  className="aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] cursor-pointer bg-[var(--mm-bg-elevated)]"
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
                </div>
              ))}
            </div>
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
