import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Calendar,
  ChevronLeft,
  ChevronRight,
  FileImage,
  Loader2,
  MapPin,
  Maximize2,
  ScanFace,
  Users,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetDetail, AssetSummary, FaceDetectionOut } from '../api/types';
import { isEditableElement } from '../keyboard/useVimRouter';

export interface FaceContextModalProps {
  open: boolean;
  faces: FaceDetectionOut[];
  initialIndex: number;
  groupLabel: string;
  onClose: () => void;
  onOpenInLoupe?: (asset: AssetSummary) => void;
}

function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function formatCaptureDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

function formatAssetLocation(detail: AssetDetail | null): string | null {
  if (!detail) return null;
  if (detail.location_short && detail.location_short.trim()) {
    return detail.location_short.trim();
  }
  if (!detail.location) return null;
  const parts = [
    detail.location.locality,
    detail.location.city,
    detail.location.region,
    detail.location.country,
  ].filter((p): p is string => Boolean(p && p.trim()));
  return parts.length > 0 ? parts.join(', ') : null;
}

const SUPPRESSED_BACKGROUND_KEYS = new Set([
  '?',
  ',',
  'a',
  'g',
  'G',
  'j',
  'k',
  'p',
  'x',
  'u',
  '/',
  'Enter',
  '0',
  '1',
  '2',
  '3',
  '4',
  '5',
]);

export function FaceContextModal({
  open,
  faces,
  initialIndex,
  groupLabel,
  onClose,
  onOpenInLoupe,
}: FaceContextModalProps) {
  const safeInitialIndex = useMemo(() => {
    if (faces.length === 0) return 0;
    return Math.max(0, Math.min(faces.length - 1, initialIndex));
  }, [faces.length, initialIndex]);

  const [activeIndex, setActiveIndex] = useState(safeInitialIndex);
  const [showFaceBox, setShowFaceBox] = useState(true);
  const [assetDetail, setAssetDetail] = useState<AssetDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [openingLoupe, setOpeningLoupe] = useState(false);

  const detailCacheRef = useRef<Map<number, AssetDetail>>(new Map());

  // Sync active index and highlight state whenever modal opens or target changes
  useEffect(() => {
    if (!open) return;
    setActiveIndex(safeInitialIndex);
    setShowFaceBox(true);
  }, [open, safeInitialIndex, faces]);

  const currentFace: FaceDetectionOut | null =
    open && faces.length > 0 ? (faces[activeIndex] ?? faces[0] ?? null) : null;
  const currentAssetId = currentFace?.asset_id ?? null;

  const hasPrev = activeIndex > 0;
  const hasNext = activeIndex < faces.length - 1;

  const handlePrev = useCallback(() => {
    setActiveIndex((idx) => (idx > 0 ? idx - 1 : idx));
  }, []);

  const handleNext = useCallback(() => {
    setActiveIndex((idx) => (idx < faces.length - 1 ? idx + 1 : idx));
  }, [faces.length]);

  const handleToggleFaceBox = useCallback(() => {
    setShowFaceBox((prev) => !prev);
  }, []);

  // Fetch full asset details asynchronously for context clues (date, location, filename, other people)
  useEffect(() => {
    if (!open || currentAssetId === null) {
      setAssetDetail(null);
      setLoadingDetail(false);
      return;
    }

    const cached = detailCacheRef.current.get(currentAssetId);
    if (cached) {
      setAssetDetail(cached);
      setLoadingDetail(false);
      return;
    }

    let cancelled = false;
    setAssetDetail(null);
    setLoadingDetail(true);

    apiClient
      .getAsset(currentAssetId)
      .then((detail) => {
        if (cancelled) return;
        detailCacheRef.current.set(currentAssetId, detail);
        setAssetDetail(detail);
      })
      .catch(() => {
        if (!cancelled) setAssetDetail(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, currentAssetId]);

  // Image loading & fallback chain (starts loading loupe_2560 immediately without waiting on getAsset)
  const [imgState, setImgState] = useState<{
    assetId: number | null;
    failedUrls: string[];
    loadedUrl: string | null;
  }>({ assetId: null, failedUrls: [], loadedUrl: null });

  const failedUrls = imgState.assetId === currentAssetId ? imgState.failedUrls : [];
  const loadedUrl = imgState.assetId === currentAssetId ? imgState.loadedUrl : null;

  const matchingDetail =
    assetDetail && currentAssetId !== null && assetDetail.id === currentAssetId
      ? assetDetail
      : null;

  const imageCandidates = useMemo(() => {
    if (currentAssetId === null) return [];
    const raw = [
      matchingDetail?.loupe_url ?? `/media/proxy/${currentAssetId}/loupe_2560`,
      matchingDetail?.grid_url ?? `/media/proxy/${currentAssetId}/grid_640`,
      matchingDetail?.micro_url ?? `/media/proxy/${currentAssetId}/micro_320`,
      matchingDetail?.original_url ?? `/media/original/${currentAssetId}`,
    ];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const url of raw) {
      if (url && !seen.has(url)) {
        seen.add(url);
        list.push(url);
      }
    }
    return list;
  }, [
    currentAssetId,
    matchingDetail?.loupe_url,
    matchingDetail?.grid_url,
    matchingDetail?.micro_url,
    matchingDetail?.original_url,
  ]);

  const activeImageUrl = imageCandidates.find((u) => !failedUrls.includes(u)) ?? null;
  const isImageLoaded = Boolean(activeImageUrl && loadedUrl === activeImageUrl);

  const handleImageLoad = (url: string) => {
    setImgState((prev) =>
      prev.assetId === currentAssetId
        ? { ...prev, loadedUrl: url }
        : { assetId: currentAssetId, failedUrls: [], loadedUrl: url },
    );
  };

  const handleImageError = (url: string) => {
    setImgState((prev) => {
      if (prev.assetId !== currentAssetId) {
        return { assetId: currentAssetId, failedUrls: [url], loadedUrl: null };
      }
      if (prev.failedUrls.includes(url)) return prev;
      return { ...prev, failedUrls: [...prev.failedUrls, url] };
    });
  };

  // Keyboard navigation in capture phase so modal keys don't leak into background vim router
  useEffect(() => {
    if (!open) return;

    const onKeyDown = (e: KeyboardEvent) => {
      const inEditable =
        isEditableElement(e.target) || isEditableElement(document.activeElement);

      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
        return;
      }

      if (inEditable) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      if (e.key === 'ArrowLeft' || e.key === 'h') {
        e.preventDefault();
        e.stopPropagation();
        handlePrev();
        return;
      }

      if (e.key === 'ArrowRight' || e.key === 'l') {
        e.preventDefault();
        e.stopPropagation();
        handleNext();
        return;
      }

      if (e.key === 'f') {
        e.preventDefault();
        e.stopPropagation();
        handleToggleFaceBox();
        return;
      }

      if (SUPPRESSED_BACKGROUND_KEYS.has(e.key)) {
        e.stopPropagation();
      }
    };

    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, onClose, handlePrev, handleNext, handleToggleFaceBox]);

  const handleOpenInLoupe = async () => {
    if (!onOpenInLoupe || currentAssetId === null) return;
    if (matchingDetail) {
      onOpenInLoupe(matchingDetail);
      return;
    }
    setOpeningLoupe(true);
    try {
      const fetched = await apiClient.getAsset(currentAssetId);
      detailCacheRef.current.set(currentAssetId, fetched);
      onOpenInLoupe(fetched);
    } catch {
      // Fallback minimal AssetSummary if asset detail endpoint is momentarily unavailable
      onOpenInLoupe({
        id: currentAssetId,
        library_id: 0,
        rel_path: '',
        filename: `Photo #${currentAssetId}`,
        media_type: 'photo',
        width: null,
        height: null,
        aspect_ratio: null,
        captured_at: null,
        rating: 0,
        flag: 'none',
        has_live_photo: false,
        has_raw_pair: false,
        location_short: null,
        scene_summary: null,
        blurhash_or_color: null,
        micro_url: `/media/proxy/${currentAssetId}/micro_320`,
        grid_url: `/media/proxy/${currentAssetId}/grid_640`,
      });
    } finally {
      setOpeningLoupe(false);
    }
  };

  if (!open || !currentFace) return null;

  // Compute clamped normalized highlight box coordinates for the inspected face
  const boxX = clampUnit(currentFace.bbox_x);
  const boxY = clampUnit(currentFace.bbox_y);
  const boxW = Math.max(0, Math.min(1 - boxX, clampUnit(currentFace.bbox_w)));
  const boxH = Math.max(0, Math.min(1 - boxY, clampUnit(currentFace.bbox_h)));
  const hasValidBbox = boxW > 0 && boxH > 0;

  // Other already-named people appearing in the same photo (helpful recognition clue)
  const otherNamedFaces = (matchingDetail?.faces ?? []).filter(
    (f) =>
      f.id !== currentFace.id &&
      f.assignment_state !== 'ignored_non_face' &&
      Boolean(f.person_name && f.person_name.trim()),
  );
  const otherPeopleNames: string[] = [];
  const seenNames = new Set<string>();
  for (const f of otherNamedFaces) {
    const name = f.person_name!.trim();
    const key = name.toLowerCase();
    if (!seenNames.has(key)) {
      seenNames.add(key);
      otherPeopleNames.push(name);
    }
  }

  const formattedDate = formatCaptureDate(matchingDetail?.captured_at);
  const formattedLocation = formatAssetLocation(matchingDetail);
  const filename = matchingDetail?.filename ?? `Photo #${currentFace.asset_id}`;

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col bg-black/80 backdrop-blur-sm text-[var(--mm-fg)]"
      role="dialog"
      aria-modal="true"
      aria-label={`${groupLabel} · Face ${activeIndex + 1} of ${faces.length}`}
      data-testid="face-context-modal"
      onClick={onClose}
    >
      {/* Top Context Header */}
      <header
        className="shrink-0 px-4 py-2.5 border-b border-white/10 bg-[#0d0e14]/90 flex flex-wrap items-center justify-between gap-3 select-none"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          {currentFace.crop_url && (
            <img
              src={currentFace.crop_url}
              alt=""
              aria-hidden="true"
              className="w-7 h-7 rounded-full object-cover border border-[var(--mm-accent)]/70 shrink-0"
            />
          )}
          <div className="flex items-center gap-2 min-w-0 flex-wrap">
            <h2
              data-testid="face-context-title"
              className="text-xs sm:text-sm font-semibold text-white truncate"
            >
              {groupLabel} · Face {activeIndex + 1} of {faces.length}
            </h2>
            {currentFace.person_name ? (
              <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                {currentFace.person_name}
              </span>
            ) : currentFace.suggested_person_name ? (
              <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
                Maybe {currentFace.suggested_person_name}
              </span>
            ) : null}
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {/* Prev / Next Face Stepper */}
          <div className="flex items-center gap-1 mr-1">
            <button
              type="button"
              data-testid="face-context-prev-btn"
              onClick={handlePrev}
              disabled={!hasPrev}
              aria-label="Previous face"
              title="Previous face (← or h)"
              className="inline-flex items-center gap-1 px-2 py-1 text-xs border border-white/15 bg-white/5 hover:bg-white/12 text-white disabled:opacity-30 disabled:cursor-not-allowed mm-radius transition-colors"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Prev</span>
            </button>
            <button
              type="button"
              data-testid="face-context-next-btn"
              onClick={handleNext}
              disabled={!hasNext}
              aria-label="Next face"
              title="Next face (→ or l)"
              className="inline-flex items-center gap-1 px-2 py-1 text-xs border border-white/15 bg-white/5 hover:bg-white/12 text-white disabled:opacity-30 disabled:cursor-not-allowed mm-radius transition-colors"
            >
              <span className="hidden sm:inline">Next</span>
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>

          {/* Toggle Face Highlight Box */}
          <button
            type="button"
            data-testid="face-context-toggle-box"
            aria-pressed={showFaceBox}
            aria-label="Toggle face highlight"
            title="Show / Hide face highlight box (f)"
            onClick={handleToggleFaceBox}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border mm-radius transition-colors ${
              showFaceBox
                ? 'border-[var(--mm-accent)]/70 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                : 'border-white/15 bg-white/5 text-white/75 hover:text-white hover:bg-white/10'
            }`}
          >
            <ScanFace className="w-3.5 h-3.5" />
            <span>Highlight</span>
          </button>

          {/* Optional Open in Loupe Button */}
          {onOpenInLoupe && (
            <button
              type="button"
              data-testid="face-context-open-loupe"
              disabled={openingLoupe}
              onClick={() => void handleOpenInLoupe()}
              title="Open full photo in Loupe view"
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-white/15 bg-white/8 hover:border-[var(--mm-accent)] hover:bg-white/15 text-white mm-radius transition-colors disabled:opacity-50"
            >
              <Maximize2 className="w-3.5 h-3.5" />
              <span>Open in Loupe</span>
            </button>
          )}

          {/* Close */}
          <button
            type="button"
            data-testid="face-context-close-btn"
            onClick={onClose}
            aria-label="Close photo context"
            title="Close (Esc)"
            className="p-1.5 text-white/75 hover:text-white hover:bg-white/10 mm-radius transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </header>

      {/* Main Photo Stage */}
      <div className="flex-1 min-h-0 relative flex items-center justify-center p-4 overflow-hidden select-none">
        {/* Stage Prev Button */}
        {faces.length > 1 && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              handlePrev();
            }}
            disabled={!hasPrev}
            aria-label="Previous sample photo"
            className="absolute left-3 z-10 p-2 rounded-full bg-black/55 hover:bg-black/80 text-white disabled:opacity-20 disabled:cursor-not-allowed transition-colors border border-white/15"
          >
            <ChevronLeft className="w-5 h-5" />
          </button>
        )}

        {/* Tightly Shrink-Wrapped Image Container for Pixel-Accurate Bounding Box Alignment */}
        {activeImageUrl ? (
          <div
            data-testid="face-context-image-frame"
            className="relative inline-block leading-none"
            onClick={(e) => e.stopPropagation()}
          >
            {!isImageLoaded && (
              <div
                data-testid="face-context-loading-indicator"
                className="pointer-events-none absolute top-3 left-1/2 -translate-x-1/2 z-20 inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-mono-tabular text-white/90 bg-black/75 border border-white/15 rounded-full shadow-lg"
              >
                <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />
                <span>Loading photo…</span>
              </div>
            )}

            <img
              key={`${currentFace.asset_id}-${activeImageUrl}`}
              src={activeImageUrl}
              alt={filename}
              data-testid="face-context-photo"
              onLoad={() => handleImageLoad(activeImageUrl)}
              onError={() => handleImageError(activeImageUrl)}
              className="block max-h-[78vh] max-w-[88vw] w-auto h-auto select-none mm-radius shadow-2xl"
            />

            {/* Face Highlight Overlay (matches image exact rendered aspect box) */}
            {showFaceBox && (
              <div
                data-testid="face-context-overlay"
                className="absolute inset-0 pointer-events-none"
              >
                {/* Subtle labels for other already-named faces in the photo */}
                {otherNamedFaces.map((other) => {
                  const ox = clampUnit(other.bbox_x);
                  const oy = clampUnit(other.bbox_y);
                  const ow = Math.max(0, Math.min(1 - ox, clampUnit(other.bbox_w)));
                  const oh = Math.max(0, Math.min(1 - oy, clampUnit(other.bbox_h)));
                  if (ow <= 0 || oh <= 0) return null;
                  return (
                    <div
                      key={other.id}
                      data-testid={`face-context-other-box-${other.id}`}
                      style={{
                        left: `${ox * 100}%`,
                        top: `${oy * 100}%`,
                        width: `${ow * 100}%`,
                        height: `${oh * 100}%`,
                      }}
                      className="absolute border border-white/50 rounded-sm shadow-[0_0_0_1px_rgba(0,0,0,0.45)]"
                    >
                      <span className="absolute -bottom-5 left-1/2 -translate-x-1/2 whitespace-nowrap px-1.5 py-0.5 text-[10px] font-medium rounded bg-black/80 text-white/90 shadow">
                        {other.person_name}
                      </span>
                    </div>
                  );
                })}

                {/* Primary Accent Highlight Box around the clicked face */}
                {hasValidBbox && (
                  <div
                    data-testid="face-context-highlight-box"
                    style={{
                      left: `${boxX * 100}%`,
                      top: `${boxY * 100}%`,
                      width: `${boxW * 100}%`,
                      height: `${boxH * 100}%`,
                    }}
                    className="absolute border-2 border-[var(--mm-accent)] rounded-sm shadow-[0_0_0_1px_rgba(0,0,0,0.75),0_0_18px_rgba(0,0,0,0.45)]"
                  />
                )}
              </div>
            )}
          </div>
        ) : (
          <div
            onClick={(e) => e.stopPropagation()}
            className="px-6 py-8 border border-white/15 bg-[#12131c] mm-radius text-xs text-white/75 text-center"
          >
            Preview unavailable for {filename}
          </div>
        )}

        {/* Stage Next Button */}
        {faces.length > 1 && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              handleNext();
            }}
            disabled={!hasNext}
            aria-label="Next sample photo"
            className="absolute right-3 z-10 p-2 rounded-full bg-black/55 hover:bg-black/80 text-white disabled:opacity-20 disabled:cursor-not-allowed transition-colors border border-white/15"
          >
            <ChevronRight className="w-5 h-5" />
          </button>
        )}
      </div>

      {/* Bottom Context Clues Footer */}
      <footer
        data-testid="face-context-footer"
        className="shrink-0 px-4 py-2.5 border-t border-white/10 bg-[#0d0e14]/90 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-xs text-white/80"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 min-w-0">
          {loadingDetail && !matchingDetail ? (
            <span className="inline-flex items-center gap-1.5 text-[11px] font-mono-tabular text-white/60">
              <Loader2 className="w-3 h-3 animate-spin" />
              <span>Loading photo details…</span>
            </span>
          ) : (
            <>
              {formattedDate && (
                <span
                  data-testid="face-context-date"
                  className="inline-flex items-center gap-1.5 font-mono-tabular text-white/90"
                >
                  <Calendar className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                  <span>{formattedDate}</span>
                </span>
              )}

              {formattedLocation && (
                <span
                  data-testid="face-context-location"
                  className="inline-flex items-center gap-1.5 text-white/90"
                >
                  <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                  <span>{formattedLocation}</span>
                </span>
              )}

              <span
                data-testid="face-context-filename"
                title={matchingDetail?.rel_path || filename}
                className="inline-flex items-center gap-1.5 font-mono-tabular text-white/65 truncate max-w-[260px]"
              >
                <FileImage className="w-3.5 h-3.5 shrink-0 opacity-75" />
                <span className="truncate">{filename}</span>
              </span>

              {otherPeopleNames.length > 0 && (
                <div
                  data-testid="face-context-other-people"
                  className="inline-flex items-center gap-1.5 flex-wrap"
                >
                  <Users className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                  <span className="text-white/60">Also in photo:</span>
                  {otherPeopleNames.map((name) => (
                    <span
                      key={name}
                      className="px-1.5 py-0.5 text-[11px] font-medium rounded border border-white/15 bg-white/10 text-white"
                    >
                      {name}
                    </span>
                  ))}
                </div>
              )}
            </>
          )}
        </div>

        <div className="hidden md:flex items-center gap-2 text-[11px] font-mono-tabular text-white/50 shrink-0">
          <span>←/→ step</span>
          <span>·</span>
          <span>f highlight</span>
          <span>·</span>
          <span>Esc close</span>
        </div>
      </footer>
    </div>
  );
}
