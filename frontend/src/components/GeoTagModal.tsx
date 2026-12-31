import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  Cloud,
  Compass,
  FolderOpen,
  Globe,
  HardDrive,
  Home,
  Loader2,
  MapPin,
  Minus,
  Plus,
  Search,
  Sparkles,
  Trash2,
  X,
  ZoomIn,
} from 'lucide-react';
import {
  clearAssetsGeo,
  type CloudGeoEstimateResponse,
  type CloudGeoRecommendResponse,
  estimateCloudGeo,
  type GeoRecommendation,
  type GeoSearchItem,
  type GeoTagResponse,
  getGeoRecommendations,
  getRecentLocations,
  getSavedPlaces,
  type RawExifMode,
  type RecentLocation,
  reverseGeo,
  runCloudGeo,
  type SavedPlace,
  saveSavedPlace,
  searchGeo,
  tagAssetsGeo,
} from '../api/geo';
import type { AssetSummary } from '../api/types';
import {
  LeafletMapCanvas,
  type MapCandidatePin,
  type MapLayerStyle,
} from './LeafletMapCanvas';

const RAW_EXT_REGEX = /\.(arw|cr2|cr3|nef|nrw|dng|raf|orf|rw2|pef|srw|sr2|srf|iiq|3fr|x3f)$/i;

export interface OptimisticGeoSavePayload {
  assetIds: number[];
  lat: number;
  lon: number;
  placeName: string | null;
  displayLabel: string;
  writeExif: boolean;
  rawMode: RawExifMode;
}

export interface GeoTagModalProps {
  open: boolean;
  assets: AssetSummary[];
  initialLat?: number | null;
  initialLon?: number | null;
  initialPlaceName?: string | null;
  initialRecommendations?: GeoRecommendation[];
  offlineMode: boolean;
  mapOnlineTiles: boolean;
  onEnableOnlineTiles?: () => void;
  onClose: () => void;
  onTagged: (result: GeoTagResponse) => void;
  onOptimisticSave?: (payload: OptimisticGeoSavePayload) => void;
  onCleared?: (assetIds: number[]) => void;
}

function formatSignalLabel(signal: string): string {
  switch (signal) {
    case 'temporal_sync':
      return 'Phone / Time Sync';
    case 'visual_similarity':
      return 'Visual Match';
    case 'folder_sibling':
      return 'Same Folder';
    case 'clue_match':
      return 'Scene / Folder Clue';
    case 'cloud_ai':
      return 'Cloud AI';
    default:
      return signal;
  }
}

export function GeoTagModal({
  open,
  assets,
  initialLat = null,
  initialLon = null,
  initialPlaceName = null,
  initialRecommendations,
  offlineMode,
  mapOnlineTiles,
  onEnableOnlineTiles,
  onClose,
  onTagged,
  onOptimisticSave,
  onCleared,
}: GeoTagModalProps) {
  const assetIds = useMemo(() => assets.map((a) => a.id), [assets]);
  const hasRawFiles = useMemo(
    () => assets.some((a) => RAW_EXT_REGEX.test(a.filename || a.rel_path || '')),
    [assets],
  );
  const allowOnline = mapOnlineTiles && !offlineMode;

  const [layerStyle, setLayerStyle] = useState<MapLayerStyle>('dark');
  const [mapCenter, setMapCenter] = useState<{ lat: number; lon: number; zoom: number }>({
    lat: initialLat ?? 40.4406,
    lon: initialLon ?? -79.9959,
    zoom: initialLat != null ? 14 : 4,
  });
  const [flyToSeq, setFlyToSeq] = useState(0);

  const [pinLat, setPinLat] = useState<number | null>(initialLat);
  const [pinLon, setPinLon] = useState<number | null>(initialLon);
  const [placeName, setPlaceName] = useState<string>(initialPlaceName ?? '');
  const [resolvedPath, setResolvedPath] = useState<string>(initialPlaceName ?? '');
  const [reversing, setReversing] = useState(false);

  // Search state
  const [searchQuery, setSearchQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [searchResults, setSearchResults] = useState<GeoSearchItem[]>([]);
  const [searchOpen, setSearchOpen] = useState(false);

  // Recent locations & Saved Places (Home, etc.)
  const [recentLocations, setRecentLocations] = useState<RecentLocation[]>([]);
  const [savedPlaces, setSavedPlaces] = useState<SavedPlace[]>([]);
  const [savingPlaceNotice, setSavingPlaceNotice] = useState<string | null>(null);
  const [savingPlaceBusy, setSavingPlaceBusy] = useState(false);

  // Local AI Recommendations + Clock Offset
  const [recommendations, setRecommendations] = useState<GeoRecommendation[]>(
    initialRecommendations ?? [],
  );
  const [loadingRecs, setLoadingRecs] = useState(false);
  const [clockOffsetMinutes, setClockOffsetMinutes] = useState(0);

  // Cloud AI Geolocation
  const [cloudEstimate, setCloudEstimate] = useState<CloudGeoEstimateResponse | null>(null);
  const [loadingCloudEst, setLoadingCloudEst] = useState(false);
  const [runningCloud, setRunningCloud] = useState(false);
  const [cloudResult, setCloudResult] = useState<CloudGeoRecommendResponse | null>(null);
  const [cloudError, setCloudError] = useState<string | null>(null);

  // EXIF & RAW write controls
  const [writeExif, setWriteExif] = useState(true);
  const [rawMode, setRawMode] = useState<RawExifMode>('sidecar_xmp');

  // Save / clear state
  const [saving, setSaving] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // In-modal Full-Size Photo Preview Lightbox (inspect without losing map pin!)
  const [lightbox, setLightbox] = useState<{
    items: Array<{ id: number; filename: string; subtitle?: string }>;
    index: number;
  } | null>(null);

  const searchTimerRef = useRef<number | null>(null);

  // Reset state whenever modal opens for a new asset set
  useEffect(() => {
    if (!open) return;
    const startLat = initialLat ?? initialRecommendations?.[0]?.lat ?? null;
    const startLon = initialLon ?? initialRecommendations?.[0]?.lon ?? null;
    const startPlace = initialPlaceName ?? initialRecommendations?.[0]?.place_name ?? '';
    const startPath = initialPlaceName ?? initialRecommendations?.[0]?.display_path ?? '';

    setPinLat(startLat);
    setPinLon(startLon);
    setPlaceName(startPlace);
    setResolvedPath(startPath);
    setMapCenter({
      lat: startLat ?? 39.8,
      lon: startLon ?? -98.5,
      zoom: startLat != null ? 14 : 4,
    });
    setFlyToSeq((s) => s + 1);
    setSearchQuery('');
    setSearchResults([]);
    setSearchOpen(false);
    setCloudEstimate(null);
    setCloudResult(null);
    setCloudError(null);
    setError(null);
    setClockOffsetMinutes(0);
    setRecommendations(initialRecommendations ?? []);

    void getRecentLocations()
      .then(setRecentLocations)
      .catch(() => setRecentLocations([]));
    void getSavedPlaces()
      .then(setSavedPlaces)
      .catch(() => setSavedPlaces([]));
    setSavingPlaceNotice(null);
  }, [open, initialLat, initialLon, initialPlaceName, initialRecommendations, assetIds.join(',')]);

  // Fetch local multi-signal AI recommendations whenever modal opens or clock offset changes
  useEffect(() => {
    if (!open || assetIds.length === 0) return;
    let cancelled = false;
    setLoadingRecs(true);
    getGeoRecommendations({
      asset_ids: assetIds.slice(0, 50),
      window_hours: 6,
      clock_offset_minutes: clockOffsetMinutes,
      include_visual: true,
    })
      .then((recs) => {
        if (cancelled) return;
        setRecommendations(recs);
        // If no pin was pre-selected and we got a strong recommendation, preview it on map
        if (pinLat === null && pinLon === null && recs[0]) {
          setMapCenter({ lat: recs[0].lat, lon: recs[0].lon, zoom: 13 });
          setFlyToSeq((s) => s + 1);
        }
      })
      .catch(() => {
        // ignore recommendation errors
      })
      .finally(() => {
        if (!cancelled) setLoadingRecs(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, clockOffsetMinutes, assetIds.join(',')]);

  // Capture Escape (closes Lightbox first, else closes GeoTagModal) + Arrow keys in Lightbox
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (lightbox) {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopImmediatePropagation();
          setLightbox(null);
          return;
        }
        if (e.key === 'ArrowLeft') {
          e.preventDefault();
          e.stopImmediatePropagation();
          setLightbox((prev) =>
            prev ? { ...prev, index: Math.max(0, prev.index - 1) } : null,
          );
          return;
        }
        if (e.key === 'ArrowRight') {
          e.preventDefault();
          e.stopImmediatePropagation();
          setLightbox((prev) =>
            prev ? { ...prev, index: Math.min(prev.items.length - 1, prev.index + 1) } : null,
          );
          return;
        }
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (!saving && !clearing) onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, lightbox, saving, clearing, onClose]);

  // Debounced place / address / POI search
  useEffect(() => {
    if (!open) return;
    const q = searchQuery.trim();
    if (q.length < 2) {
      setSearchResults([]);
      setSearching(false);
      return;
    }
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    setSearching(true);
    searchTimerRef.current = window.setTimeout(() => {
      searchGeo(q, {
        limit: 8,
        online: !offlineMode,
        lat: mapCenter.lat,
        lon: mapCenter.lon,
      })
        .then((res) => {
          setSearchResults(res.items);
          setSearchOpen(true);
        })
        .catch(() => setSearchResults([]))
        .finally(() => setSearching(false));
    }, 260);
    return () => {
      if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    };
  }, [open, searchQuery, offlineMode, mapCenter.lat, mapCenter.lon]);

  if (!open) return null;

  const handlePinPlaced = (lat: number, lon: number, explicitName?: string, explicitPath?: string) => {
    setPinLat(lat);
    setPinLon(lon);
    setError(null);
    if (explicitName !== undefined) {
      setPlaceName(explicitName);
      setResolvedPath(explicitPath || explicitName);
      return;
    }
    setReversing(true);
    reverseGeo(lat, lon, !offlineMode)
      .then((rev) => {
        setPlaceName(rev.place_name);
        setResolvedPath(rev.display_path);
      })
      .catch(() => {
        setResolvedPath(`${lat.toFixed(5)}, ${lon.toFixed(5)}`);
      })
      .finally(() => setReversing(false));
  };

  const handlePickSearchItem = (item: GeoSearchItem) => {
    setSearchOpen(false);
    setSearchQuery(item.display_name);
    setMapCenter({ lat: item.lat, lon: item.lon, zoom: 15 });
    setFlyToSeq((s) => s + 1);
    handlePinPlaced(item.lat, item.lon, item.short_name, item.display_name);
  };

  const handlePickRecommendation = (rec: GeoRecommendation) => {
    setMapCenter({ lat: rec.lat, lon: rec.lon, zoom: 15 });
    setFlyToSeq((s) => s + 1);
    handlePinPlaced(rec.lat, rec.lon, rec.place_name, rec.display_path);
  };

  const handleRequestCloudEstimate = async () => {
    setCloudError(null);
    setLoadingCloudEst(true);
    try {
      const est = await estimateCloudGeo(assetIds.slice(0, 3));
      setCloudEstimate(est);
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingCloudEst(false);
    }
  };

  const handleRunCloudLocate = async () => {
    setCloudError(null);
    setRunningCloud(true);
    try {
      const res = await runCloudGeo(assetIds.slice(0, 3), true);
      setCloudResult(res);
      setCloudEstimate(null);
      if (res.recommendation) {
        setRecommendations((prev) => [
          res.recommendation!,
          ...prev.filter((r) => !r.signals.includes('cloud_ai')),
        ]);
        handlePickRecommendation(res.recommendation);
      }
    } catch (err) {
      setCloudError(err instanceof Error ? err.message : String(err));
    } finally {
      setRunningCloud(false);
    }
  };

  const handleSave = async () => {
    if (pinLat === null || pinLon === null || saving) return;
    if (onOptimisticSave) {
      const label =
        placeName.trim() || resolvedPath.trim() || `${pinLat.toFixed(5)}, ${pinLon.toFixed(5)}`;
      onOptimisticSave({
        assetIds,
        lat: pinLat,
        lon: pinLon,
        placeName: placeName.trim() || null,
        displayLabel: label,
        writeExif,
        rawMode,
      });
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const res = await tagAssetsGeo({
        asset_ids: assetIds,
        lat: pinLat,
        lon: pinLon,
        place_name: placeName.trim() || null,
        write_exif: writeExif,
        raw_mode: rawMode,
        background: writeExif,
      });
      if (res.tagged_count === 0 && res.failed_count > 0) {
        setError(res.results[0]?.error || 'Failed to write GPS tag.');
        return;
      }
      onTagged(res);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleClearGps = async () => {
    if (clearing || saving) return;
    setClearing(true);
    setError(null);
    try {
      await clearAssetsGeo({
        asset_ids: assetIds,
        write_exif: writeExif,
        raw_mode: rawMode,
      });
      onCleared?.(assetIds);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setClearing(false);
    }
  };

  const candidatePins: MapCandidatePin[] = recommendations.map((rec, idx) => ({
    id: `rec-${idx}`,
    lat: rec.lat,
    lon: rec.lon,
    label: rec.place_name || rec.display_path,
    confidence: rec.confidence,
    active:
      pinLat !== null &&
      pinLon !== null &&
      Math.abs(pinLat - rec.lat) < 0.0005 &&
      Math.abs(pinLon - rec.lon) < 0.0005,
  }));

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="geotag-modal-title"
      data-testid="geotag-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-3 md:p-6"
      onClick={() => {
        if (!saving && !clearing) onClose();
      }}
    >
      <div
        className="w-full max-w-6xl h-[88vh] max-h-[820px] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-3 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <MapPin className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
            <h2 id="geotag-modal-title" className="text-sm font-semibold truncate">
              Set GPS Location
            </h2>
            <span className="px-2 py-0.5 text-[11px] font-mono-tabular rounded-full bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] border border-[var(--mm-accent)]/35">
              {assets.length} {assets.length === 1 ? 'photo' : 'photos'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            {!mapOnlineTiles && !offlineMode && onEnableOnlineTiles && (
              <button
                type="button"
                data-testid="geotag-enable-online-map-btn"
                onClick={onEnableOnlineTiles}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius"
              >
                <Globe className="w-3.5 h-3.5" />
                <span>Enable Online Map Layers</span>
              </button>
            )}
            <button
              type="button"
              aria-label="Close GPS dialog"
              onClick={onClose}
              disabled={saving || clearing}
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-40"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </header>

        {/* Main 2-Column Body */}
        <div className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12">
          {/* Left: Address/POI Search + Interactive Leaflet Map + Recent Locations */}
          <div className="lg:col-span-7 flex flex-col min-h-0 border-b lg:border-b-0 lg:border-r border-[var(--mm-border)]">
            {/* Search Box */}
            <div className="p-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/70 relative z-20">
              <div className="relative flex items-center">
                <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2.5 pointer-events-none" />
                <input
                  type="text"
                  data-testid="geotag-search-input"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onFocus={() => {
                    if (searchResults.length > 0) setSearchOpen(true);
                  }}
                  placeholder="Search address, landmark, restaurant, park, or paste lat, lon…"
                  className="w-full pl-8 pr-8 py-1.5 text-xs bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
                />
                {searching && (
                  <Loader2 className="w-3.5 h-3.5 text-[var(--mm-accent)] animate-spin absolute right-2.5" />
                )}
                {!searching && searchQuery && (
                  <button
                    type="button"
                    aria-label="Clear place search"
                    onClick={() => {
                      setSearchQuery('');
                      setSearchResults([]);
                      setSearchOpen(false);
                    }}
                    className="absolute right-2 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>

              {searchOpen && searchResults.length > 0 && (
                <div
                  data-testid="geotag-search-results"
                  className="absolute left-3 right-3 mt-1 max-h-60 overflow-y-auto border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius divide-y divide-[var(--mm-border)]/50 z-30"
                >
                  {searchResults.map((item, idx) => (
                    <button
                      key={`${item.lat}-${item.lon}-${idx}`}
                      type="button"
                      data-testid={`geotag-search-result-${idx}`}
                      onClick={() => handlePickSearchItem(item)}
                      className="w-full px-3 py-2 text-left hover:bg-[var(--mm-accent)]/12 transition-colors flex items-start justify-between gap-2"
                    >
                      <div className="min-w-0">
                        <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                          {item.short_name}
                        </div>
                        {item.subtitle && (
                          <div className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                            {item.subtitle}
                          </div>
                        )}
                      </div>
                      <span className="shrink-0 text-[10px] font-mono-tabular px-1.5 py-0.5 rounded bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                        {item.source}
                      </span>
                    </button>
                  ))}
                </div>
              )}

              {/* Saved Places (Home, etc.) + Recent locations quick chips */}
              {(savedPlaces.length > 0 || recentLocations.length > 0) && (
                <div className="mt-2 flex items-center gap-1.5 overflow-x-auto pb-0.5">
                  {savedPlaces.map((sp) => (
                    <button
                      key={sp.id}
                      type="button"
                      data-testid={`geotag-saved-place-${sp.id}`}
                      onClick={() => {
                        setMapCenter({ lat: sp.lat, lon: sp.lon, zoom: 15 });
                        setFlyToSeq((s) => s + 1);
                        handlePinPlaced(sp.lat, sp.lon, sp.name, sp.display_path || sp.name);
                      }}
                      className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/22 rounded-full transition-colors"
                      title={sp.address || sp.display_path}
                    >
                      {sp.is_home ? (
                        <Home className="w-2.5 h-2.5" />
                      ) : (
                        <MapPin className="w-2.5 h-2.5" />
                      )}
                      <span className="max-w-[130px] truncate">{sp.name}</span>
                    </button>
                  ))}
                  {recentLocations.length > 0 && (
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] shrink-0 ml-1">
                      Recent:
                    </span>
                  )}
                  {recentLocations.slice(0, 4).map((loc, idx) => (
                    <button
                      key={`${loc.lat}-${loc.lon}-${idx}`}
                      type="button"
                      onClick={() => {
                        setMapCenter({ lat: loc.lat, lon: loc.lon, zoom: 15 });
                        setFlyToSeq((s) => s + 1);
                        handlePinPlaced(loc.lat, loc.lon, loc.label, loc.display_path);
                      }}
                      className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] rounded-full transition-colors"
                    >
                      <MapPin className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                      <span className="max-w-[130px] truncate">{loc.label}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* Interactive Map Canvas */}
            <div className="flex-1 relative min-h-[260px]">
              <LeafletMapCanvas
                centerLat={mapCenter.lat}
                centerLon={mapCenter.lon}
                zoom={mapCenter.zoom}
                layerStyle={layerStyle}
                allowOnlineTiles={allowOnline}
                selectedPin={
                  pinLat !== null && pinLon !== null
                    ? { lat: pinLat, lon: pinLon, label: placeName || undefined }
                    : null
                }
                draggablePin={true}
                onPinChange={(lat, lon) => handlePinPlaced(lat, lon)}
                candidatePins={candidatePins}
                onCandidatePinClick={(pin) => {
                  const found = recommendations.find(
                    (r) => Math.abs(r.lat - pin.lat) < 0.0001 && Math.abs(r.lon - pin.lon) < 0.0001,
                  );
                  if (found) handlePickRecommendation(found);
                }}
                flyToSeq={flyToSeq}
                testId="geotag-leaflet-map"
              />

              {/* Layer Switcher Pill */}
              <div className="absolute top-2.5 left-2.5 z-[400] flex items-center gap-0.5 p-0.5 bg-[#0f111a]/90 border border-[var(--mm-border)] mm-radius shadow-lg">
                {(
                  [
                    { id: 'dark', label: 'Dark' },
                    { id: 'streets', label: 'Streets' },
                    { id: 'satellite', label: 'Satellite' },
                    { id: 'terrain', label: 'Terrain' },
                    { id: 'offline', label: 'Offline' },
                  ] as const
                ).map((item) => {
                  const disabled = item.id !== 'offline' && !allowOnline;
                  const active =
                    (allowOnline ? layerStyle : 'offline') === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      disabled={disabled}
                      onClick={() => setLayerStyle(item.id)}
                      className={`px-2 py-0.5 text-[10px] font-medium rounded transition-colors ${
                        active
                          ? 'bg-[var(--mm-accent)] text-[#0f111a]'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-35'
                      }`}
                    >
                      {item.label}
                    </button>
                  );
                })}
              </div>

              {/* Zoom Buttons */}
              <div className="absolute bottom-3 right-3 z-[400] flex flex-col gap-1">
                <button
                  type="button"
                  aria-label="Zoom in"
                  onClick={() => {
                    setMapCenter((c) => ({ ...c, zoom: Math.min(18, c.zoom + 1) }));
                    setFlyToSeq((s) => s + 1);
                  }}
                  className="p-1.5 bg-[#0f111a]/90 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
                >
                  <Plus className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  aria-label="Zoom out"
                  onClick={() => {
                    setMapCenter((c) => ({ ...c, zoom: Math.max(2, c.zoom - 1) }));
                    setFlyToSeq((s) => s + 1);
                  }}
                  className="p-1.5 bg-[#0f111a]/90 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
                >
                  <Minus className="w-3.5 h-3.5" />
                </button>
              </div>

              <div className="absolute bottom-3 left-3 z-[400] px-2.5 py-1 text-[10px] bg-[#0f111a]/88 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded-full">
                Click anywhere on the map or drag the pin to place GPS
              </div>
            </div>
          </div>

          {/* Right: Selected Pin Details + AI Recommendations + Cloud AI + EXIF Options */}
          <div className="lg:col-span-5 flex flex-col min-h-0 overflow-y-auto p-4 space-y-4 bg-[var(--mm-bg-elevated)]">
            {/* Clickable Preview Strip (opens high-res lightbox without losing map pin) */}
            <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
              {assets.slice(0, 7).map((a, idx) => (
                <button
                  key={a.id}
                  type="button"
                  data-testid={`geotag-preview-${a.id}`}
                  title={`Click to inspect ${a.filename} full size`}
                  onClick={() =>
                    setLightbox({
                      items: assets.map((item) => ({
                        id: item.id,
                        filename: item.filename,
                        subtitle: item.captured_at?.replace('T', ' ').slice(0, 19),
                      })),
                      index: idx,
                    })
                  }
                  className="group/thumb relative w-14 h-14 rounded overflow-hidden border border-[var(--mm-border)] hover:border-[var(--mm-accent)] shrink-0 bg-black/30"
                >
                  <img
                    src={a.micro_url ?? undefined}
                    alt={a.filename}
                    className="w-full h-full object-cover group-hover/thumb:scale-105 transition-transform"
                  />
                  <span className="absolute inset-0 bg-black/0 group-hover/thumb:bg-black/35 transition-colors flex items-center justify-center">
                    <ZoomIn className="w-4 h-4 text-white opacity-0 group-hover/thumb:opacity-100 transition-opacity drop-shadow" />
                  </span>
                </button>
              ))}
              {assets.length > 7 && (
                <button
                  type="button"
                  title={`Browse all ${assets.length} selected photos full size`}
                  onClick={() =>
                    setLightbox({
                      items: assets.map((item) => ({
                        id: item.id,
                        filename: item.filename,
                        subtitle: item.captured_at?.replace('T', ' ').slice(0, 19),
                      })),
                      index: 7,
                    })
                  }
                  className="w-14 h-14 rounded border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] hover:bg-[var(--mm-accent)]/12 flex flex-col items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] shrink-0 transition-colors"
                >
                  <span>+{assets.length - 7}</span>
                  <span className="text-[9px] font-sans">View</span>
                </button>
              )}
            </div>

            {/* Active Pin Coordinates & Place Label */}
            <section className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius space-y-2">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                <span className="inline-flex items-center gap-1.5">
                  <Compass className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  Selected Location
                </span>
                {reversing && <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />}
              </div>
              {pinLat !== null && pinLon !== null ? (
                <>
                  <div className="text-xs font-medium text-[var(--mm-fg)]">
                    {resolvedPath || `${pinLat.toFixed(5)}, ${pinLon.toFixed(5)}`}
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-[11px] font-mono-tabular">
                    <label className="block">
                      <span className="text-[10px] text-[var(--mm-fg-muted)]">Latitude</span>
                      <input
                        type="number"
                        step="0.00001"
                        data-testid="geotag-lat-input"
                        value={pinLat}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          if (Number.isFinite(v) && v >= -90 && v <= 90) setPinLat(v);
                        }}
                        className="mt-0.5 w-full px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)]"
                      />
                    </label>
                    <label className="block">
                      <span className="text-[10px] text-[var(--mm-fg-muted)]">Longitude</span>
                      <input
                        type="number"
                        step="0.00001"
                        data-testid="geotag-lon-input"
                        value={pinLon}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          if (Number.isFinite(v) && v >= -180 && v <= 180) setPinLon(v);
                        }}
                        className="mt-0.5 w-full px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)]"
                      />
                    </label>
                  </div>
                  <label className="block text-[11px]">
                    <span className="text-[10px] text-[var(--mm-fg-muted)]">
                      Place / Landmark Label (optional)
                    </span>
                    <input
                      type="text"
                      data-testid="geotag-place-input"
                      value={placeName}
                      onChange={(e) => setPlaceName(e.target.value)}
                      placeholder="e.g. PNC Park, Home, Cabin…"
                      className="mt-0.5 w-full px-2 py-1 text-xs bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <button
                      type="button"
                      data-testid="geotag-set-home-btn"
                      disabled={savingPlaceBusy}
                      onClick={async () => {
                        setSavingPlaceBusy(true);
                        setSavingPlaceNotice(null);
                        try {
                          const res = await saveSavedPlace({
                            id: 'home',
                            name: 'Home',
                            address: resolvedPath || null,
                            lat: pinLat,
                            lon: pinLon,
                            radius_m: 250,
                            is_home: true,
                            apply_to_existing: true,
                          });
                          setSavedPlaces(res.items);
                          setPlaceName('Home');
                          setResolvedPath(res.place.display_path || 'Home');
                          setSavingPlaceNotice(
                            `Saved as Home · updated ${res.relabeled_count.toLocaleString()} nearby photos`,
                          );
                        } catch (err) {
                          setError(err instanceof Error ? err.message : String(err));
                        } finally {
                          setSavingPlaceBusy(false);
                        }
                      }}
                      className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-medium border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/22 mm-radius disabled:opacity-45"
                    >
                      <Home className="w-3 h-3" />
                      <span>Set as Home (relabels nearby photos)</span>
                    </button>
                    {placeName.trim() && placeName.trim().toLowerCase() !== 'home' && (
                      <button
                        type="button"
                        disabled={savingPlaceBusy}
                        onClick={async () => {
                          setSavingPlaceBusy(true);
                          setSavingPlaceNotice(null);
                          try {
                            const res = await saveSavedPlace({
                              name: placeName.trim(),
                              address: resolvedPath || null,
                              lat: pinLat,
                              lon: pinLon,
                              radius_m: 200,
                              is_home: false,
                              apply_to_existing: true,
                            });
                            setSavedPlaces(res.items);
                            setSavingPlaceNotice(
                              `Saved "${res.place.name}" · updated ${res.relabeled_count.toLocaleString()} nearby photos`,
                            );
                          } catch (err) {
                            setError(err instanceof Error ? err.message : String(err));
                          } finally {
                            setSavingPlaceBusy(false);
                          }
                        }}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius disabled:opacity-45"
                      >
                        <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
                        <span>Save &ldquo;{placeName.trim()}&rdquo; as Named Place</span>
                      </button>
                    )}
                  </div>
                  {savingPlaceNotice && (
                    <div className="text-[11px] text-[var(--mm-success)]">
                      {savingPlaceNotice}
                    </div>
                  )}
                </>
              ) : (
                <div className="text-xs text-[var(--mm-fg-muted)]">
                  Search a place, click the map, or accept an AI recommendation below.
                </div>
              )}
            </section>

            {/* Multi-Signal AI Recommendations */}
            <section className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Sparkles className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                  <span>AI GPS Recommendations</span>
                </div>
                <div className="flex items-center gap-1 text-[10px] text-[var(--mm-fg-muted)]">
                  <Clock className="w-3 h-3" />
                  <span>Clock offset:</span>
                  <select
                    aria-label="Camera clock offset"
                    data-testid="geotag-clock-offset"
                    value={clockOffsetMinutes}
                    onChange={(e) => setClockOffsetMinutes(Number(e.target.value))}
                    className="bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded px-1 py-0.5 text-[10px] text-[var(--mm-fg)]"
                  >
                    <option value={-180}>-3h</option>
                    <option value={-120}>-2h</option>
                    <option value={-60}>-1h (DST)</option>
                    <option value={0}>0m</option>
                    <option value={60}>+1h (DST)</option>
                    <option value={120}>+2h</option>
                    <option value={180}>+3h</option>
                  </select>
                </div>
              </div>

              {loadingRecs ? (
                <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius flex items-center gap-2 text-xs text-[var(--mm-fg-muted)]">
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                  <span>Checking phone timestamps, visual matches &amp; folder clues…</span>
                </div>
              ) : recommendations.length === 0 ? (
                <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius text-[11px] text-[var(--mm-fg-muted)]">
                  No automatic local match found. Try adjusting Camera Clock Offset, searching a
                  place, or asking Cloud AI below.
                </div>
              ) : (
                <div className="space-y-2" data-testid="geotag-recommendations-list">
                  {recommendations.map((rec, idx) => {
                    const isSelected =
                      pinLat !== null &&
                      pinLon !== null &&
                      Math.abs(pinLat - rec.lat) < 0.0005 &&
                      Math.abs(pinLon - rec.lon) < 0.0005;
                    return (
                      <button
                        key={`${rec.lat}-${rec.lon}-${idx}`}
                        type="button"
                        data-testid={`geotag-rec-${idx}`}
                        onClick={() => handlePickRecommendation(rec)}
                        className={`w-full text-left p-2.5 border mm-radius transition-colors space-y-1.5 ${
                          isSelected
                            ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/12'
                            : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="text-xs font-semibold text-[var(--mm-fg)] truncate">
                              {rec.place_name || rec.display_path}
                            </div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                              {rec.display_path}
                            </div>
                          </div>
                          <span className="shrink-0 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded-full bg-[var(--mm-success)]/15 text-[var(--mm-success)] border border-[var(--mm-success)]/40">
                            {Math.round(rec.confidence * 100)}%
                          </span>
                        </div>
                        <div className="flex flex-wrap gap-1">
                          {rec.signals.map((sig) => (
                            <span
                              key={sig}
                              className="px-1.5 py-0.5 text-[10px] rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-accent)]"
                            >
                              {formatSignalLabel(sig)}
                            </span>
                          ))}
                        </div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                          {rec.reason}
                        </div>
                        {rec.evidence.length > 0 && (
                          <div className="flex items-center gap-1.5 pt-0.5">
                            {rec.evidence.slice(0, 4).map((ev, evIdx) => (
                              <span
                                key={ev.asset_id}
                                role="button"
                                tabIndex={0}
                                title={
                                  ev.camera
                                    ? `Inspect matched photo: ${ev.filename} (${ev.camera})`
                                    : `Inspect matched photo: ${ev.filename}`
                                }
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setLightbox({
                                    items: rec.evidence.map((m) => ({
                                      id: m.asset_id,
                                      filename: m.filename,
                                      subtitle: m.camera
                                        ? `Matched evidence · ${m.camera}`
                                        : 'Matched evidence photo',
                                    })),
                                    index: evIdx,
                                  });
                                }}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter' || e.key === ' ') {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    setLightbox({
                                      items: rec.evidence.map((m) => ({
                                        id: m.asset_id,
                                        filename: m.filename,
                                        subtitle: m.camera
                                          ? `Matched evidence · ${m.camera}`
                                          : 'Matched evidence photo',
                                      })),
                                      index: evIdx,
                                    });
                                  }
                                }}
                                className="w-9 h-9 rounded overflow-hidden border border-[var(--mm-border)] hover:border-[var(--mm-accent)] inline-block shrink-0"
                              >
                                <img
                                  src={ev.micro_url}
                                  alt={ev.filename}
                                  className="w-full h-full object-cover"
                                />
                              </span>
                            ))}
                          </div>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}

              {/* Opt-in Cloud AI Geolocation */}
              <div className="pt-1">
                {!cloudEstimate ? (
                  <button
                    type="button"
                    data-testid="geotag-cloud-ask-btn"
                    disabled={loadingCloudEst || runningCloud || offlineMode}
                    onClick={() => void handleRequestCloudEstimate()}
                    className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius disabled:opacity-45"
                  >
                    {loadingCloudEst || runningCloud ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Cloud className="w-3.5 h-3.5" />
                    )}
                    <span>
                      {runningCloud
                        ? 'Asking Cloud AI to locate photo…'
                        : offlineMode
                          ? 'Cloud AI Geolocation (Offline)'
                          : 'Ask Cloud AI to Find or Verify Location'}
                    </span>
                  </button>
                ) : (
                  <div
                    data-testid="geotag-cloud-confirm-box"
                    className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 mm-radius space-y-2 text-[11px]"
                  >
                    <div className="font-semibold text-[var(--mm-fg)] flex items-center justify-between">
                      <span>Cloud AI Geolocation ({cloudEstimate.model_id})</span>
                      <span className="font-mono-tabular text-[var(--mm-accent)]">
                        ~${cloudEstimate.estimated_cost_usd.toFixed(4)}
                      </span>
                    </div>
                    <p className="text-[var(--mm-fg-muted)] leading-snug">
                      {cloudEstimate.privacy_note}
                    </p>
                    <div className="flex items-center justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setCloudEstimate(null)}
                        className="px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        data-testid="geotag-cloud-confirm-btn"
                        disabled={runningCloud}
                        onClick={() => void handleRunCloudLocate()}
                        className="inline-flex items-center gap-1 px-2.5 py-1 font-semibold bg-[var(--mm-accent)] text-[#0f111a] mm-radius"
                      >
                        {runningCloud ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <Sparkles className="w-3 h-3" />
                        )}
                        <span>Run Cloud AI</span>
                      </button>
                    </div>
                  </div>
                )}

                {cloudResult && !cloudResult.found && (
                  <div className="mt-2 p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[11px] text-[var(--mm-fg-muted)] mm-radius">
                    Cloud AI could not determine a confident location: {cloudResult.reasoning}
                  </div>
                )}
                {cloudError && (
                  <div className="mt-2 p-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/10 text-[11px] text-[var(--mm-danger)] mm-radius">
                    {cloudError}
                  </div>
                )}
              </div>
            </section>

            {/* EXIF & RAW File Writing Options */}
            <section className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius space-y-2 text-xs">
              <div className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                <HardDrive className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>EXIF Metadata Writing</span>
              </div>
              <label className="flex items-start gap-2 cursor-pointer select-none">
                <input
                  type="checkbox"
                  data-testid="geotag-write-exif-checkbox"
                  checked={writeExif}
                  onChange={(e) => setWriteExif(e.target.checked)}
                  className="mt-0.5 accent-[var(--mm-accent)]"
                />
                <span className="text-[11px] text-[var(--mm-fg)]">
                  Write GPS coordinates into file EXIF metadata{' '}
                  <span className="text-[var(--mm-fg-muted)]">
                    (preserves file dates &amp; keeps catalog in sync)
                  </span>
                </span>
              </label>

              {writeExif && (
                <div className="pl-5 pt-1 space-y-1">
                  <div className="text-[10px] font-medium text-[var(--mm-fg-muted)] flex items-center gap-1">
                    <FolderOpen className="w-3 h-3" />
                    <span>
                      Camera RAW files (.ARW, .CR3, .NEF, .DNG)
                      {hasRawFiles ? ' — detected in selection' : ''}:
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-2 text-[11px]">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="geotag-raw-mode"
                        data-testid="geotag-raw-sidecar"
                        checked={rawMode === 'sidecar_xmp'}
                        onChange={() => setRawMode('sidecar_xmp')}
                        className="accent-[var(--mm-accent)]"
                      />
                      <span>XMP sidecar (Recommended)</span>
                    </label>
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="radio"
                        name="geotag-raw-mode"
                        data-testid="geotag-raw-inplace"
                        checked={rawMode === 'in_place'}
                        onChange={() => setRawMode('in_place')}
                        className="accent-[var(--mm-warning)]"
                      />
                      <span>Write in-place into RAW</span>
                    </label>
                  </div>
                </div>
              )}
            </section>

            {error && (
              <div
                role="alert"
                data-testid="geotag-error"
                className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)] mm-radius flex items-start gap-2"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{error}</span>
              </div>
            )}
          </div>
        </div>

        {/* Footer */}
        <footer className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-between gap-3 shrink-0">
          <div>
            {initialLat !== null && initialLon !== null && (
              <button
                type="button"
                data-testid="geotag-clear-btn"
                disabled={clearing || saving}
                onClick={() => void handleClearGps()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 mm-radius disabled:opacity-40"
              >
                {clearing ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Trash2 className="w-3.5 h-3.5" />
                )}
                <span>Clear GPS</span>
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              disabled={saving || clearing}
              className="px-3 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-45"
            >
              Cancel
            </button>
            <button
              type="button"
              data-testid="geotag-save-btn"
              disabled={pinLat === null || pinLon === null || saving || clearing}
              onClick={() => void handleSave()}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#0f111a] hover:opacity-90 mm-radius disabled:opacity-40"
            >
              {saving ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Writing GPS…</span>
                </>
              ) : (
                <>
                  <Check className="w-3.5 h-3.5" />
                  <span>
                    Save GPS Tag ({assets.length} {assets.length === 1 ? 'photo' : 'photos'})
                  </span>
                </>
              )}
            </button>
          </div>
        </footer>
      </div>
      {/* High-Res In-Modal Photo Preview Lightbox */}
      {lightbox && lightbox.items[lightbox.index] && (
        <div
          data-testid="geotag-photo-lightbox"
          className="fixed inset-0 z-[70] bg-black/90 backdrop-blur-sm flex flex-col p-4"
          onClick={(e) => {
            e.stopPropagation();
            setLightbox(null);
          }}
        >
          <div
            className="flex items-center justify-between gap-3 pb-3 text-xs text-white"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="min-w-0">
              <div className="font-semibold truncate">
                {lightbox.items[lightbox.index]!.filename}
              </div>
              <div className="text-[11px] text-white/65 font-mono-tabular">
                {lightbox.index + 1} / {lightbox.items.length}
                {lightbox.items[lightbox.index]!.subtitle
                  ? ` · ${lightbox.items[lightbox.index]!.subtitle}`
                  : ''}
              </div>
            </div>
            <button
              type="button"
              aria-label="Close photo preview"
              onClick={() => setLightbox(null)}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-white/25 hover:border-white/60 bg-black/50 text-white mm-radius"
            >
              <X className="w-3.5 h-3.5" />
              <span>Close (Esc)</span>
            </button>
          </div>

          <div
            className="flex-1 min-h-0 relative flex items-center justify-center"
            onClick={(e) => e.stopPropagation()}
          >
            {lightbox.items.length > 1 && (
              <button
                type="button"
                aria-label="Previous photo"
                disabled={lightbox.index === 0}
                onClick={() =>
                  setLightbox((prev) =>
                    prev ? { ...prev, index: Math.max(0, prev.index - 1) } : null,
                  )
                }
                className="absolute left-2 z-10 p-2 rounded-full bg-black/65 hover:bg-black/90 text-white border border-white/20 disabled:opacity-25"
              >
                <ChevronLeft className="w-5 h-5" />
              </button>
            )}

            <img
              src={`/media/proxy/${lightbox.items[lightbox.index]!.id}/loupe_2560`}
              alt={lightbox.items[lightbox.index]!.filename}
              onError={(e) => {
                const target = e.currentTarget;
                if (!target.dataset.fallback) {
                  target.dataset.fallback = '1';
                  target.src = `/media/proxy/${lightbox.items[lightbox.index]!.id}/grid_640`;
                }
              }}
              className="max-w-full max-h-full object-contain rounded shadow-2xl select-none"
            />

            {lightbox.items.length > 1 && (
              <button
                type="button"
                aria-label="Next photo"
                disabled={lightbox.index >= lightbox.items.length - 1}
                onClick={() =>
                  setLightbox((prev) =>
                    prev
                      ? { ...prev, index: Math.min(prev.items.length - 1, prev.index + 1) }
                      : null,
                  )
                }
                className="absolute right-2 z-10 p-2 rounded-full bg-black/65 hover:bg-black/90 text-white border border-white/20 disabled:opacity-25"
              >
                <ChevronRight className="w-5 h-5" />
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
