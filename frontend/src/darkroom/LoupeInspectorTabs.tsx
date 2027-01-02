import React from 'react';
import {
  Calendar,
  Camera,
  Check,
  Copy,
  FileText,
  Film,
  FolderOpen,
  History,
  Info,
  MapPin,
  Mic,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  UserCheck,
  Users,
  Wand2,
} from 'lucide-react';
import type {
  AssetDetail,
  AssetSummary,
  LocationSource,
  VideoKeyframeOut,
  VideoTranscriptSegmentOut,
} from '../api/types';
import { LeafletMapCanvas } from '../components/LeafletMapCanvas';
import {
  formatMediaType,
  formatQualityExposure,
  formatQualityFraming,
  formatQualitySharpness,
  formatTimestampMmSs,
} from '../utils/labels';

export type InspectorTabId = 'develop' | 'info' | 'history' | 'ai';

function formatBytes(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function getParentFolderPath(relPath: string): string {
  const normalized = relPath.replace(/\\/g, '/').replace(/^\/+/, '');
  const idx = normalized.lastIndexOf('/');
  return idx > 0 ? normalized.slice(0, idx) : '';
}

function formatLocationBadge(source: LocationSource | null): { label: string; tone: string } {
  const s = (source ?? '').toLowerCase();
  if (s === 'manual' || s === 'user_override') {
    return {
      label: 'Manual',
      tone: 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]',
    };
  }
  if (s === 'vlm' || s === 'vlm_inferred') {
    return {
      label: 'AI Estimated',
      tone: 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]',
    };
  }
  return {
    label: 'GPS',
    tone: 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]',
  };
}

function qualityTone(val: string | null): string {
  const v = (val ?? '').toLowerCase();
  if (
    v.includes('sharp') ||
    v.includes('good') ||
    v.includes('well') ||
    v.includes('balanced') ||
    v.includes('strong')
  ) {
    return 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]';
  }
  if (
    v.includes('blur') ||
    v.includes('poor') ||
    v.includes('over') ||
    v.includes('under') ||
    v.includes('bad')
  ) {
    return 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]';
  }
  return 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]';
}

export interface InspectorPersonPill {
  id: number;
  name: string;
  faceCropUrl: string | null;
}

export interface LoupeInspectorTabsProps {
  open: boolean;
  activeTab: InspectorTabId;
  onSelectTab: (tab: InspectorTabId) => void;
  isVideo: boolean;
  hasParametricChanges: boolean;
  historyCount: number;
  activeAiBadgeCount: number;
  asset: AssetSummary;
  detail: AssetDetail | null;
  loadingDetail: boolean;
  inspectorPeople: InspectorPersonPill[];
  captionDraft: string;
  savingCaption: boolean;
  captionSaved: boolean;
  lastSavedCaption: string;
  copiedPath: boolean;
  retagging: boolean;
  retagQueued: boolean;
  detectedOcrText: string;
  scanningOcr: boolean;
  ocrError: string | null;
  copiedOcr: boolean;
  videoKeyframes: VideoKeyframeOut[];
  videoTranscriptSegments: VideoTranscriptSegmentOut[];
  activeTranscriptSec: number | null;
  transcribingVideo: boolean;
  analyzingVideo: boolean;
  videoNotice: string | null;
  videoError: string | null;
  offlineMode: boolean;
  mapOnlineTiles: boolean;
  onCaptionChange: (val: string) => void;
  onSaveCaption: () => void;
  onCopyRelPath: () => void;
  onRequestDelete: () => void;
  onRetag: () => void;
  onScanOcr: () => void;
  onCopyOcrText: () => void;
  onSeekVideoTo: (sec: number) => void;
  onTranscribeVideo: () => void;
  onAnalyzeVideo: () => void;
  onAutoDevelopLocal: () => void;
  onApplyMyStyle: () => void;
  onFilterTimeline?: (patch: {
    tag?: string;
    camera?: string;
    lens?: string;
    country?: string;
    city?: string;
    year?: number;
  }) => void;
  onOpenInFolders?: (libraryId: number, folderPath: string) => void;
  onOpenOnMap?: (lat: number, lon: number, assetId: number) => void;
  onOpenPerson?: (personId: number) => void;
  onSetLocation?: (
    assets: AssetSummary[],
    init?: { lat?: number | null; lon?: number | null; placeName?: string | null },
  ) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  developContent: React.ReactNode;
  historyContent: React.ReactNode;
}

export function LoupeInspectorTabs({
  open,
  activeTab,
  onSelectTab,
  isVideo,
  hasParametricChanges,
  historyCount,
  activeAiBadgeCount,
  asset,
  detail,
  loadingDetail,
  inspectorPeople,
  captionDraft,
  savingCaption,
  captionSaved,
  lastSavedCaption,
  copiedPath,
  retagging,
  retagQueued,
  detectedOcrText,
  scanningOcr,
  ocrError,
  copiedOcr,
  videoKeyframes,
  videoTranscriptSegments,
  activeTranscriptSec,
  transcribingVideo,
  analyzingVideo,
  videoNotice,
  videoError,
  offlineMode,
  mapOnlineTiles,
  onCaptionChange,
  onSaveCaption,
  onCopyRelPath,
  onRequestDelete,
  onRetag,
  onScanOcr,
  onCopyOcrText,
  onSeekVideoTo,
  onTranscribeVideo,
  onAnalyzeVideo,
  onAutoDevelopLocal,
  onApplyMyStyle,
  onFilterTimeline,
  onOpenInFolders,
  onOpenOnMap,
  onOpenPerson,
  onSetLocation,
  onEditDate,
  developContent,
  historyContent,
}: LoupeInspectorTabsProps) {
  if (!open) return null;

  const effectiveTab: InspectorTabId =
    isVideo && (activeTab === 'develop' || activeTab === 'history') ? 'info' : activeTab;

  const locationParts = detail?.location
    ? [
        detail.location.country,
        detail.location.region,
        detail.location.city,
        detail.location.locality,
      ].filter((p): p is string => Boolean(p && p.trim()))
    : [];

  const tabs: Array<{
    id: InspectorTabId;
    label: string;
    icon: React.ReactNode;
    hidden?: boolean;
    badge?: React.ReactNode;
  }> = [
    {
      id: 'develop',
      label: 'Develop',
      icon: <SlidersHorizontal className="w-3 h-3" />,
      hidden: isVideo,
      badge: hasParametricChanges ? (
        <span className="w-1.5 h-1.5 rounded-full bg-[var(--mm-accent)]" />
      ) : null,
    },
    {
      id: 'info',
      label: 'Info & EXIF',
      icon: <Info className="w-3 h-3" />,
    },
    {
      id: 'history',
      label: 'History',
      icon: <History className="w-3 h-3" />,
      hidden: isVideo,
      badge:
        historyCount > 1 ? (
          <span className="font-mono-tabular text-[9px] opacity-80">{historyCount}</span>
        ) : null,
    },
    {
      id: 'ai',
      label: 'AI',
      icon: <Sparkles className="w-3 h-3" />,
      badge:
        activeAiBadgeCount > 0 ? (
          <span className="font-mono-tabular text-[9px] px-1 rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]">
            {activeAiBadgeCount}
          </span>
        ) : null,
    },
  ];

  return (
    <aside
      aria-label={effectiveTab === 'develop' ? 'Photo Editor' : 'Asset Inspector'}
      data-testid={effectiveTab === 'develop' ? 'loupe-edit-panel' : 'loupe-inspector'}
      className="w-80 xl:w-96 shrink-0 border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] flex flex-col min-h-0"
    >
      {/* Unified Docked Inspector Tab Strip */}
      <nav
        role="tablist"
        aria-label="Darkroom Inspector Tabs"
        data-testid="loupe-inspector-tabs"
        className="shrink-0 flex items-center border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/60 px-1.5 pt-1.5 gap-1"
      >
        {tabs
          .filter((t) => !t.hidden)
          .map((t) => {
            const active = effectiveTab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={`inspector-tab-${t.id}`}
                onClick={() => onSelectTab(t.id)}
                className={`flex-1 inline-flex items-center justify-center gap-1 px-1.5 py-1.5 text-[11px] font-medium rounded-t border-b-2 transition-colors whitespace-nowrap ${
                  active
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)]'
                    : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {t.icon}
                <span>{t.label}</span>
                {t.badge}
              </button>
            );
          })}
      </nav>

      {/* Scrollable Active Tab Body */}
      <div className="flex-1 overflow-y-auto p-4 text-xs">
        {effectiveTab === 'develop' && developContent}

        {effectiveTab === 'history' && historyContent}

        {effectiveTab === 'info' && (
          <div className="space-y-5">
            {/* File Section */}
            <section className="space-y-1.5">
              <div className="flex items-start justify-between gap-2">
                <h2 className="text-sm font-semibold text-[var(--mm-fg)] break-all leading-snug">
                  {asset.filename}
                </h2>
                <span className="px-1.5 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] rounded shrink-0">
                  {formatMediaType(asset.media_type)}
                </span>
              </div>
              <div className="space-y-1">
                <p className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] break-all">
                  {asset.rel_path}
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  {onOpenInFolders && (
                    <button
                      type="button"
                      data-testid="inspector-show-in-folders-btn"
                      onClick={() =>
                        onOpenInFolders(asset.library_id, getParentFolderPath(asset.rel_path))
                      }
                      title="Open containing folder in Folders view"
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] mm-radius transition-colors"
                    >
                      <FolderOpen className="w-3 h-3 text-[var(--mm-accent)]" />
                      <span>Show in Folders</span>
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid="inspector-copy-path-btn"
                    aria-label="Copy path"
                    onClick={onCopyRelPath}
                    title="Copy relative file path"
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
                  >
                    {copiedPath ? (
                      <>
                        <Check className="w-3 h-3 text-[var(--mm-success)]" />
                        <span className="text-[var(--mm-success)]">Copied</span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3 h-3" />
                        <span>Copy path</span>
                      </>
                    )}
                  </button>
                  <button
                    type="button"
                    data-testid="inspector-delete-btn"
                    aria-label="Delete file from disk"
                    onClick={onRequestDelete}
                    title="Move photo to Trash or delete permanently (Del)"
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius transition-colors"
                  >
                    <Trash2 className="w-3 h-3" />
                    <span>Delete</span>
                  </button>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-1 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                {asset.width && asset.height && (
                  <span>
                    {asset.width} × {asset.height}
                  </span>
                )}
                {detail && <span>{formatBytes(detail.byte_size)}</span>}
                {asset.captured_at &&
                  (() => {
                    const formattedDate = asset.captured_at.replace('T', ' ').slice(0, 19);
                    const captureYear = Number(asset.captured_at.slice(0, 4));
                    if (onFilterTimeline && Number.isFinite(captureYear) && captureYear > 1900) {
                      return (
                        <button
                          type="button"
                          data-testid="inspector-date-filter-btn"
                          onClick={() => onFilterTimeline({ year: captureYear })}
                          title={`Filter Timeline by ${captureYear}`}
                          className="hover:underline hover:text-[var(--mm-accent)] transition-colors cursor-pointer"
                        >
                          {formattedDate}
                        </button>
                      );
                    }
                    return <span>{formattedDate}</span>;
                  })()}
                {onEditDate && (
                  <button
                    type="button"
                    data-testid="inspector-edit-date-btn"
                    onClick={() => onEditDate([asset])}
                    title="Edit capture date & EXIF DateTimeOriginal"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-sans border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] mm-radius transition-colors"
                  >
                    <Calendar className="w-2.5 h-2.5" />
                    <span>Edit Date</span>
                  </button>
                )}
              </div>
            </section>

            {/* People in this photo */}
            {!isVideo && inspectorPeople.length > 0 && (
              <section
                data-testid="inspector-people-section"
                className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
              >
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <Users className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>People in this photo</span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {inspectorPeople.map((person) => (
                    <button
                      key={person.id}
                      type="button"
                      data-testid={`inspector-person-pill-${person.id}`}
                      onClick={() => onOpenPerson?.(person.id)}
                      disabled={!onOpenPerson}
                      title={`View ${person.name} in People`}
                      className="inline-flex items-center gap-1.5 pl-1 pr-2.5 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] rounded-full transition-colors disabled:cursor-default"
                    >
                      {person.faceCropUrl ? (
                        <img
                          src={person.faceCropUrl}
                          alt=""
                          className="w-4 h-4 rounded-full object-cover border border-[var(--mm-border)]"
                        />
                      ) : (
                        <span className="w-4 h-4 rounded-full bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] flex items-center justify-center">
                          <UserCheck className="w-2.5 h-2.5" />
                        </span>
                      )}
                      <span>{person.name}</span>
                    </button>
                  ))}
                </div>
              </section>
            )}

            {/* Caption Editor */}
            <section className="space-y-1.5 pt-3 border-t border-[var(--mm-border)]">
              <label
                htmlFor="loupe-caption"
                className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block"
              >
                Caption
              </label>
              <textarea
                id="loupe-caption"
                rows={2}
                value={captionDraft}
                onChange={(e) => onCaptionChange(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                    e.preventDefault();
                    if (!savingCaption) onSaveCaption();
                  }
                }}
                onBlur={() => {
                  if (!savingCaption && captionDraft !== lastSavedCaption) {
                    onSaveCaption();
                  }
                }}
                placeholder="Add a personal note or caption…"
                className="w-full px-2.5 py-1.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius resize-none"
              />
              <div className="flex items-center justify-between">
                <span className="text-[11px] text-[var(--mm-success)]">
                  {captionSaved ? (
                    'Saved'
                  ) : (
                    <span className="text-[10px] text-[var(--mm-fg-muted)]">
                      Ctrl+Enter to save
                    </span>
                  )}
                </span>
                <button
                  type="button"
                  disabled={savingCaption}
                  title="Save Caption (Ctrl+Enter)"
                  onClick={onSaveCaption}
                  className="px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                >
                  {savingCaption ? 'Saving…' : 'Save Caption'}
                </button>
              </div>
            </section>

            {loadingDetail && !detail ? (
              <div className="py-4 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
                Loading full metadata…
              </div>
            ) : (
              <>
                {/* Camera & Exposure Block */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    <Camera className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Camera &amp; Exposure</span>
                  </div>
                  {detail?.metadata ? (
                    <div className="space-y-2 bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius">
                      {(() => {
                        const cameraLabel =
                          [detail.metadata.camera_make, detail.metadata.camera_model]
                            .filter(Boolean)
                            .join(' ') || 'Unknown Camera';
                        const cameraFilterValue =
                          detail.metadata.camera_model || detail.metadata.camera_make || '';
                        if (onFilterTimeline && cameraFilterValue) {
                          return (
                            <button
                              type="button"
                              data-testid="inspector-camera-filter-btn"
                              onClick={() => onFilterTimeline({ camera: cameraFilterValue })}
                              title={`Filter Timeline by ${cameraLabel}`}
                              className="text-left text-xs font-medium text-[var(--mm-fg)] hover:text-[var(--mm-accent)] hover:underline transition-colors cursor-pointer block"
                            >
                              {cameraLabel}
                            </button>
                          );
                        }
                        return (
                          <div className="text-xs font-medium text-[var(--mm-fg)]">
                            {cameraLabel}
                          </div>
                        );
                      })()}
                      {detail.metadata.lens_model &&
                        (onFilterTimeline ? (
                          <button
                            type="button"
                            data-testid="inspector-lens-filter-btn"
                            onClick={() =>
                              onFilterTimeline({ lens: detail.metadata!.lens_model! })
                            }
                            title={`Filter Timeline by ${detail.metadata.lens_model}`}
                            className="text-left text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:underline transition-colors cursor-pointer block"
                          >
                            {detail.metadata.lens_model}
                          </button>
                        ) : (
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            {detail.metadata.lens_model}
                          </div>
                        ))}
                      <div className="grid grid-cols-4 gap-1.5 pt-1 font-mono-tabular text-[11px]">
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">FOCAL</div>
                          <div>
                            {detail.metadata.focal_length_mm
                              ? `${detail.metadata.focal_length_mm}mm`
                              : '—'}
                          </div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">APERTURE</div>
                          <div>
                            {detail.metadata.aperture ? `f/${detail.metadata.aperture}` : '—'}
                          </div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">SHUTTER</div>
                          <div>{detail.metadata.shutter_speed ?? '—'}</div>
                        </div>
                        <div className="px-1.5 py-1 bg-[var(--mm-bg-elevated)] rounded text-center">
                          <div className="text-[9px] text-[var(--mm-fg-muted)]">ISO</div>
                          <div>{detail.metadata.iso ?? '—'}</div>
                        </div>
                      </div>
                      {detail.metadata.gps_lat !== null && detail.metadata.gps_lon !== null && (
                        onOpenOnMap ? (
                          <button
                            type="button"
                            data-testid="inspector-gps-btn"
                            onClick={() =>
                              onOpenOnMap(
                                detail.metadata!.gps_lat!,
                                detail.metadata!.gps_lon!,
                                asset.id,
                              )
                            }
                            title="Show photo location on Map"
                            className="inline-flex items-center gap-1 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:underline pt-0.5 transition-colors cursor-pointer"
                          >
                            <MapPin className="w-3 h-3 text-[var(--mm-accent)] shrink-0" />
                            <span>
                              GPS {detail.metadata.gps_lat.toFixed(5)},{' '}
                              {detail.metadata.gps_lon.toFixed(5)}
                            </span>
                          </button>
                        ) : (
                          <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] pt-0.5">
                            GPS {detail.metadata.gps_lat.toFixed(5)},{' '}
                            {detail.metadata.gps_lon.toFixed(5)}
                          </div>
                        )
                      )}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      No camera details available.
                    </p>
                  )}
                </section>

                {/* GeoNames Location Hierarchy + Live Mini-Map */}
                <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Location</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {detail?.location?.source && (
                        <span
                          className={`px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold border rounded ${
                            formatLocationBadge(detail.location.source).tone
                          }`}
                        >
                          {formatLocationBadge(detail.location.source).label}
                        </span>
                      )}
                      {onSetLocation && (
                        <button
                          type="button"
                          data-testid="inspector-set-location-btn"
                          onClick={() =>
                            onSetLocation([asset], {
                              lat: detail?.metadata?.gps_lat ?? null,
                              lon: detail?.metadata?.gps_lon ?? null,
                              placeName:
                                detail?.location?.locality ??
                                detail?.location?.city ??
                                null,
                            })
                          }
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors"
                        >
                          <MapPin className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                          <span>
                            {detail?.metadata?.gps_lat != null ? 'Edit GPS' : 'Add GPS'}
                          </span>
                        </button>
                      )}
                    </div>
                  </div>

                  {locationParts.length > 0 ? (
                    <div className="bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius text-xs text-[var(--mm-fg)]">
                      {onFilterTimeline && detail?.location ? (
                        (() => {
                          const locEntries: Array<{
                            key: string;
                            value: string;
                            filter?: { country?: string; city?: string };
                          }> = [];
                          if (detail.location.country?.trim()) {
                            locEntries.push({
                              key: 'country',
                              value: detail.location.country.trim(),
                              filter: { country: detail.location.country.trim() },
                            });
                          }
                          if (detail.location.region?.trim()) {
                            locEntries.push({
                              key: 'region',
                              value: detail.location.region.trim(),
                            });
                          }
                          if (detail.location.city?.trim()) {
                            locEntries.push({
                              key: 'city',
                              value: detail.location.city.trim(),
                              filter: { city: detail.location.city.trim() },
                            });
                          }
                          if (detail.location.locality?.trim()) {
                            locEntries.push({
                              key: 'locality',
                              value: detail.location.locality.trim(),
                            });
                          }
                          return locEntries.map((entry, idx) => (
                            <React.Fragment key={entry.key}>
                              {idx > 0 && ' › '}
                              {entry.filter ? (
                                <button
                                  type="button"
                                  data-testid={`inspector-location-${entry.key}-btn`}
                                  onClick={() => onFilterTimeline(entry.filter!)}
                                  title={`Filter Timeline by ${entry.value}`}
                                  className="hover:underline hover:text-[var(--mm-accent)] transition-colors cursor-pointer"
                                >
                                  {entry.value}
                                </button>
                              ) : (
                                <span>{entry.value}</span>
                              )}
                            </React.Fragment>
                          ));
                        })()
                      ) : (
                        locationParts.join(' › ')
                      )}
                    </div>
                  ) : (
                    <div className="flex items-center justify-between gap-2 bg-[var(--mm-bg)]/50 border border-[var(--mm-border)]/60 p-2.5 mm-radius">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        No GPS location yet.
                      </span>
                      {onSetLocation && (
                        <button
                          type="button"
                          onClick={() => onSetLocation([asset])}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
                        >
                          <Sparkles className="w-3 h-3" />
                          <span>Set or Suggest GPS</span>
                        </button>
                      )}
                    </div>
                  )}

                  {detail?.metadata?.gps_lat != null && detail?.metadata?.gps_lon != null && (
                    <div
                      data-testid="inspector-mini-map"
                      className="relative h-36 w-full overflow-hidden border border-[var(--mm-border)] mm-radius bg-[#0e1320]"
                    >
                      <LeafletMapCanvas
                        centerLat={detail.metadata.gps_lat}
                        centerLon={detail.metadata.gps_lon}
                        zoom={14}
                        layerStyle="dark"
                        allowOnlineTiles={mapOnlineTiles && !offlineMode}
                        interactive={false}
                        compact={true}
                        selectedPin={{
                          lat: detail.metadata.gps_lat,
                          lon: detail.metadata.gps_lon,
                        }}
                        testId="inspector-mini-map-leaflet"
                      />
                      <div className="absolute bottom-1.5 left-1.5 right-1.5 z-[400] flex items-center justify-between gap-1 pointer-events-none">
                        <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular bg-[#0f111a]/88 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded">
                          {detail.metadata.gps_lat.toFixed(4)}, {detail.metadata.gps_lon.toFixed(4)}
                        </span>
                        {onOpenOnMap && (
                          <button
                            type="button"
                            data-testid="inspector-mini-map-open-btn"
                            onClick={() =>
                              onOpenOnMap(
                                detail.metadata!.gps_lat!,
                                detail.metadata!.gps_lon!,
                                asset.id,
                              )
                            }
                            className="pointer-events-auto px-2 py-0.5 text-[10px] font-medium bg-[#0f111a]/92 hover:bg-[var(--mm-accent)] text-[var(--mm-accent)] hover:text-[#0f111a] border border-[var(--mm-accent)]/50 rounded transition-colors"
                          >
                            Open Full Map
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </section>

                {/* Local AI Tags */}
                <section className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Local AI Tags</span>
                    </div>
                    <button
                      type="button"
                      disabled={retagging}
                      onClick={onRetag}
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      <RefreshCw className={`w-3 h-3 ${retagging ? 'animate-spin' : ''}`} />
                      <span>{retagQueued ? 'Queued' : 'Re-tag with Local AI'}</span>
                    </button>
                  </div>

                  {detail?.vlm ? (
                    <div className="space-y-3 bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-3 mm-radius">
                      {detail.vlm.model_id && (
                        <div className="flex items-center justify-between text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          <span>{detail.vlm.model_id}</span>
                          {detail.vlm.aesthetic_tier !== null && (
                            <span className="px-1.5 py-0.5 rounded bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-semibold">
                              Quality {detail.vlm.aesthetic_tier}/5
                            </span>
                          )}
                        </div>
                      )}

                      {detail.vlm.scene_summary && (
                        <p className="text-xs leading-relaxed text-[var(--mm-fg)]">
                          {detail.vlm.scene_summary}
                        </p>
                      )}

                      <div className="flex flex-wrap gap-1.5">
                        {detail.vlm.quality_sharpness && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_sharpness,
                            )}`}
                          >
                            Sharpness: {formatQualitySharpness(detail.vlm.quality_sharpness)}
                          </span>
                        )}
                        {detail.vlm.quality_exposure && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_exposure,
                            )}`}
                          >
                            Exposure: {formatQualityExposure(detail.vlm.quality_exposure)}
                          </span>
                        )}
                        {detail.vlm.quality_framing && (
                          <span
                            className={`px-1.5 py-0.5 text-[10px] border rounded ${qualityTone(
                              detail.vlm.quality_framing,
                            )}`}
                          >
                            Framing: {formatQualityFraming(detail.vlm.quality_framing)}
                          </span>
                        )}
                      </div>

                      {(detail.vlm.setting || detail.vlm.lighting || detail.vlm.mood.length > 0) && (
                        <div className="space-y-1 text-[11px] text-[var(--mm-fg-muted)]">
                          {detail.vlm.setting && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Setting: </span>
                              {detail.vlm.setting}
                            </div>
                          )}
                          {detail.vlm.lighting && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Lighting: </span>
                              {detail.vlm.lighting}
                            </div>
                          )}
                          {detail.vlm.mood.length > 0 && (
                            <div>
                              <span className="text-[var(--mm-fg)]/70">Mood: </span>
                              {detail.vlm.mood.join(', ')}
                            </div>
                          )}
                        </div>
                      )}

                      {detail.vlm.tags.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {detail.vlm.tags.map((tag) =>
                            onFilterTimeline ? (
                              <button
                                key={tag}
                                type="button"
                                data-testid={`inspector-tag-${tag}`}
                                onClick={() => onFilterTimeline({ tag })}
                                title={`Filter Timeline by #${tag}`}
                                className="px-1.5 py-0.5 text-[10px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] hover:text-[var(--mm-accent)] hover:underline rounded transition-colors cursor-pointer"
                              >
                                #{tag}
                              </button>
                            ) : (
                              <span
                                key={tag}
                                className="px-1.5 py-0.5 text-[10px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg)] rounded"
                              >
                                #{tag}
                              </span>
                            ),
                          )}
                        </div>
                      )}

                      {detail.vlm.is_screenshot_or_doc && (
                        <div className="text-[10px] font-mono-tabular px-1.5 py-0.5 inline-block rounded border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
                          Screenshot / Document
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Not yet tagged by local AI.
                    </p>
                  )}
                </section>

                {/* Spoken Transcript & Key Moments (Video Intelligence) */}
                {isVideo && (
                  <section
                    data-testid="loupe-video-intelligence"
                    className="space-y-2.5 pt-3 border-t border-[var(--mm-border)]"
                  >
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      <Mic className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Spoken Transcript &amp; Key Moments</span>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        disabled={transcribingVideo}
                        onClick={onTranscribeVideo}
                        className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius disabled:opacity-50"
                      >
                        <Mic className="w-3 h-3" />
                        <span>
                          {transcribingVideo ? 'Transcribing…' : 'Transcribe Audio (Local)'}
                        </span>
                      </button>
                      <button
                        type="button"
                        disabled={analyzingVideo}
                        onClick={onAnalyzeVideo}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                      >
                        <Film className="w-3 h-3 text-[var(--mm-accent)]" />
                        <span>{analyzingVideo ? 'Indexing…' : 'Index Scenes'}</span>
                      </button>
                    </div>

                    {videoNotice && (
                      <div className="text-[11px] text-[var(--mm-success)]">{videoNotice}</div>
                    )}
                    {videoError && (
                      <div className="text-[11px] text-[var(--mm-danger)]">{videoError}</div>
                    )}

                    {videoKeyframes.length > 0 && (
                      <div className="space-y-1.5" data-testid="loupe-video-keyframes">
                        <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                          Key Moments ({videoKeyframes.length})
                        </div>
                        <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                          {videoKeyframes.map((kf) => (
                            <button
                              key={kf.id}
                              type="button"
                              data-testid={`video-keyframe-${kf.id}`}
                              onClick={() => onSeekVideoTo(kf.timestamp_sec)}
                              className="relative w-16 h-11 shrink-0 overflow-hidden mm-radius border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]"
                            >
                              <img
                                src={kf.thumb_url}
                                alt={`Moment at ${formatTimestampMmSs(kf.timestamp_sec)}`}
                                className="w-full h-full object-cover"
                              />
                              <span className="absolute bottom-0 inset-x-0 bg-black/75 text-[9px] font-mono-tabular text-white text-center leading-tight py-0.5">
                                {formatTimestampMmSs(kf.timestamp_sec)}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {videoTranscriptSegments.length > 0 ? (
                      <div
                        data-testid="loupe-video-transcript"
                        className="space-y-1 max-h-60 overflow-y-auto pr-0.5"
                      >
                        {videoTranscriptSegments.map((seg) => {
                          const isCurrent =
                            activeTranscriptSec !== null &&
                            Math.abs(activeTranscriptSec - seg.start_sec) < 0.5;
                          return (
                            <button
                              key={seg.id}
                              type="button"
                              data-testid={`transcript-segment-${seg.id}`}
                              onClick={() => onSeekVideoTo(seg.start_sec)}
                              className={`w-full text-left px-2.5 py-1.5 border mm-radius transition-colors flex items-start gap-2 ${
                                isCurrent
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                                  : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/70 hover:border-[var(--mm-accent)] text-[var(--mm-fg)]/90'
                              }`}
                            >
                              <span className="font-mono-tabular text-[10px] font-semibold text-[var(--mm-accent)] shrink-0 mt-0.5">
                                {formatTimestampMmSs(seg.start_sec)}
                              </span>
                              <span className="text-[11px] leading-snug">
                                &ldquo;{seg.text}&rdquo;
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    ) : (
                      <p className="text-[11px] text-[var(--mm-fg-muted)]">
                        No spoken transcript yet. Click &ldquo;Transcribe Audio (Local)&rdquo; to
                        transcribe speech privately on this computer.
                      </p>
                    )}
                  </section>
                )}

                {/* Detected Text (OCR) Section */}
                {!isVideo && (
                  <section
                    data-testid="loupe-ocr-section"
                    className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                        <FileText className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Detected Text</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {detectedOcrText && (
                          <button
                            type="button"
                            onClick={onCopyOcrText}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                          >
                            {copiedOcr ? (
                              <>
                                <Check className="w-3 h-3 text-[var(--mm-success)]" />
                                <span className="text-[var(--mm-success)]">Copied</span>
                              </>
                            ) : (
                              <>
                                <Copy className="w-3 h-3" />
                                <span>Copy Text</span>
                              </>
                            )}
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={scanningOcr}
                          onClick={onScanOcr}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                        >
                          <RefreshCw className={`w-3 h-3 ${scanningOcr ? 'animate-spin' : ''}`} />
                          <span>{scanningOcr ? 'Scanning…' : 'Scan Text Now'}</span>
                        </button>
                      </div>
                    </div>

                    {ocrError && (
                      <div className="text-[11px] text-[var(--mm-danger)]">{ocrError}</div>
                    )}

                    {detectedOcrText ? (
                      <div className="bg-[var(--mm-bg)]/70 border border-[var(--mm-border)]/70 p-2.5 mm-radius">
                        <p
                          data-testid="loupe-ocr-text"
                          className="font-mono-tabular text-[11px] text-[var(--mm-fg)]/90 whitespace-pre-wrap select-text"
                        >
                          {detectedOcrText}
                        </p>
                      </div>
                    ) : (
                      <p className="text-[11px] text-[var(--mm-fg-muted)]">
                        No text detected yet. Click &ldquo;Scan Text Now&rdquo; to read signs,
                        menus, or screenshots.
                      </p>
                    )}
                  </section>
                )}
              </>
            )}
          </div>
        )}

        {/* Dedicated AI Workspace Tab */}
        {effectiveTab === 'ai' && (
          <div data-testid="loupe-ai-tab" className="space-y-4">
            <div className="flex items-center gap-1.5">
              <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
              <h3 className="text-sm font-semibold">AI Studio Hub</h3>
            </div>

            {!isVideo && (
              <section className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Local Darkroom Intelligence
                </div>
                <div className="flex gap-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      onSelectTab('develop');
                      onAutoDevelopLocal();
                    }}
                    className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius"
                  >
                    <Sparkles className="w-3.5 h-3.5" />
                    <span>Auto Enhance</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      onSelectTab('develop');
                      onApplyMyStyle();
                    }}
                    className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 bg-[var(--mm-accent)] text-[#11121a] font-medium mm-radius"
                  >
                    <Wand2 className="w-3.5 h-3.5" />
                    <span>Apply My Style</span>
                  </button>
                </div>
              </section>
            )}

            <section className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Scene Understanding (Local VLM)
                </span>
                <button
                  type="button"
                  disabled={retagging}
                  onClick={onRetag}
                  className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                >
                  <RefreshCw className={`w-3 h-3 ${retagging ? 'animate-spin' : ''}`} />
                  <span>{retagQueued ? 'Queued' : 'Re-tag'}</span>
                </button>
              </div>
              {detail?.vlm?.scene_summary ? (
                <p className="text-[11px] leading-relaxed text-[var(--mm-fg)]">
                  {detail.vlm.scene_summary}
                </p>
              ) : (
                <p className="text-[11px] text-[var(--mm-fg-muted)]">No VLM analysis yet.</p>
              )}
            </section>

            {!isVideo && (
              <section className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Text Recognition (OCR)
                  </span>
                  <button
                    type="button"
                    disabled={scanningOcr}
                    onClick={onScanOcr}
                    className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                  >
                    <RefreshCw className={`w-3 h-3 ${scanningOcr ? 'animate-spin' : ''}`} />
                    <span>{scanningOcr ? 'Scanning…' : 'Scan Text'}</span>
                  </button>
                </div>
                {detectedOcrText ? (
                  <p className="font-mono-tabular text-[11px] text-[var(--mm-fg)]/90 whitespace-pre-wrap">
                    {detectedOcrText}
                  </p>
                ) : (
                  <p className="text-[11px] text-[var(--mm-fg-muted)]">No OCR text extracted.</p>
                )}
              </section>
            )}

            {!isVideo && (
              <button
                type="button"
                onClick={() => onSelectTab('develop')}
                className="w-full py-1.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
              >
                Open Full AI Denoise, Masks &amp; Cloud Tools in Develop →
              </button>
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
