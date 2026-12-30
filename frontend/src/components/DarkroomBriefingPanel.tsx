import { useCallback, useEffect, useState } from 'react';
import {
  CalendarHeart,
  Copy,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Star,
  Users,
  Wand2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, DarkroomBriefingResponse } from '../api/types';
import type { NavView } from '../keyboard/useVimRouter';
import type { CloudApprovalLaunch } from './CloudApprovalModal';

export const ARCHIVAL_RESTORE_INSTRUCTION =
  'Restore clarity, natural detail, and gentle lighting while strictly preserving authentic faces';

interface DarkroomBriefingPanelProps {
  open: boolean;
  onClose: () => void;
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onOpenCloudApproval: (launch: CloudApprovalLaunch) => void;
  onNavigateView: (view: NavView) => void;
}

function extractYear(iso: string | null): string | null {
  if (!iso) return null;
  const year = iso.slice(0, 4);
  return /^\d{4}$/.test(year) ? year : null;
}

export function DarkroomBriefingPanel({
  open,
  onClose,
  onOpenLoupeWithAssets,
  onOpenCloudApproval,
  onNavigateView,
}: DarkroomBriefingPanelProps) {
  const [briefing, setBriefing] = useState<DarkroomBriefingResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadBriefing = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiClient.getDarkroomBriefing();
      setBriefing(data);
    } catch (err) {
      setError(`Could not load briefing: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    void loadBriefing();
  }, [open, loadBriefing]);

  if (!open) return null;

  const jumpTo = (view: NavView) => {
    onClose();
    onNavigateView(view);
  };

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-black/70 backdrop-blur-xs p-3 sm:p-5"
      role="dialog"
      aria-modal="true"
      aria-label="Darkroom Briefing"
      data-testid="darkroom-briefing-panel"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl max-h-[88vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0 flex-wrap">
            <Sparkles className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
            <h2 className="text-sm font-semibold text-[var(--mm-fg)]">Darkroom Briefing</h2>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] rounded-full">
              <ShieldCheck className="w-3 h-3" />
              <span>100% Local · Zero Cloud</span>
            </span>
            {briefing && (
              <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                {briefing.total_assets.toLocaleString()} photos in catalog
              </span>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              disabled={loading}
              onClick={() => void loadBriefing()}
              aria-label="Refresh briefing"
              title="Refresh briefing"
              className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Darkroom Briefing"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </header>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-5">
          {loading && !briefing ? (
            <div className="py-12 text-center font-mono-tabular text-[var(--mm-fg-muted)]">
              Preparing your local briefing…
            </div>
          ) : error ? (
            <div className="p-3 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
              {error}
            </div>
          ) : briefing ? (
            <>
              {/* Quick Summary & Navigation Cards */}
              <section
                aria-label="Today's highlights"
                className="grid grid-cols-1 sm:grid-cols-3 gap-3"
              >
                <button
                  type="button"
                  data-testid="briefing-jump-on-this-day"
                  onClick={() => jumpTo('on_this_day')}
                  className="p-3 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]/70 mm-radius text-left transition-colors space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--mm-fg-muted)]">
                      <CalendarHeart className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Today&apos;s Memories</span>
                    </span>
                    <span className="font-mono-tabular text-sm font-semibold text-[var(--mm-accent)]">
                      {briefing.on_this_day_count}
                    </span>
                  </div>
                  {briefing.on_this_day_preview.length > 0 ? (
                    <div className="flex items-center gap-1">
                      {briefing.on_this_day_preview.slice(0, 4).map((item) => (
                        <div
                          key={item.id}
                          className="w-9 h-9 rounded overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shrink-0"
                        >
                          {item.micro_url || item.grid_url ? (
                            <img
                              src={item.micro_url || item.grid_url || ''}
                              alt={item.filename}
                              className="w-full h-full object-cover"
                            />
                          ) : null}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Open On This Day memories
                    </p>
                  )}
                </button>

                <button
                  type="button"
                  data-testid="briefing-jump-duplicates"
                  onClick={() => jumpTo('duplicates')}
                  className="p-3 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]/70 mm-radius text-left transition-colors flex flex-col justify-between gap-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--mm-fg-muted)]">
                      <Copy className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                      <span>Similar Photos</span>
                    </span>
                    <span className="font-mono-tabular text-sm font-semibold text-[var(--mm-fg)]">
                      {briefing.pending_duplicate_groups}
                    </span>
                  </div>
                  <p className="text-[11px] text-[var(--mm-fg-muted)]">
                    {briefing.pending_duplicate_groups > 0
                      ? `${briefing.pending_duplicate_groups} group${briefing.pending_duplicate_groups === 1 ? '' : 's'} ready for quick review`
                      : 'No pending duplicate groups'}
                    {typeof briefing.cleanup_candidate_count === 'number' &&
                      briefing.cleanup_candidate_count > 0 &&
                      ` · ${briefing.cleanup_candidate_count} Clean Up`}
                  </p>
                </button>

                <button
                  type="button"
                  data-testid="briefing-jump-people"
                  onClick={() => jumpTo('people')}
                  className="p-3 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]/70 mm-radius text-left transition-colors flex flex-col justify-between gap-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--mm-fg-muted)]">
                      <Users className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                      <span>People &amp; Pets</span>
                    </span>
                    <span className="font-mono-tabular text-sm font-semibold text-[var(--mm-fg)]">
                      {briefing.unnamed_clusters}
                    </span>
                  </div>
                  <p className="text-[11px] text-[var(--mm-fg-muted)]">
                    {briefing.unnamed_clusters > 0
                      ? `${briefing.unnamed_clusters} unnamed group${briefing.unnamed_clusters === 1 ? '' : 's'} to label`
                      : 'All detected faces & pets organized'}
                  </p>
                </button>
              </section>

              {/* Recent Top Picks */}
              <section className="space-y-2.5" data-testid="briefing-recent-keepers">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-1.5">
                    <Star className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      Recent Top Picks ({briefing.recent_burst_keepers.length})
                    </h3>
                  </div>
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                    Click any photo to open full-screen
                  </span>
                </div>

                {briefing.recent_burst_keepers.length === 0 ? (
                  <div className="p-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius text-[11px] text-[var(--mm-fg-muted)]">
                    No recent top picks yet. Rate or pick favorites as you browse your timeline.
                  </div>
                ) : (
                  <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-6 gap-2.5">
                    {briefing.recent_burst_keepers.map((asset, idx) => (
                      <button
                        key={asset.id}
                        type="button"
                        data-testid={`briefing-keeper-${asset.id}`}
                        onClick={() => {
                          onClose();
                          onOpenLoupeWithAssets(briefing.recent_burst_keepers, idx);
                        }}
                        className="group relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-left cursor-pointer"
                      >
                        {asset.grid_url || asset.micro_url ? (
                          <img
                            src={asset.grid_url || asset.micro_url || ''}
                            alt={asset.filename}
                            className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                          />
                        ) : (
                          <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] px-1">
                            {asset.filename}
                          </div>
                        )}
                        <div className="absolute inset-x-0 bottom-0 px-1.5 py-1 bg-gradient-to-t from-black/80 to-transparent text-[10px] text-white truncate">
                          {asset.location_short || asset.filename}
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </section>

              {/* Archival Rescue Candidates */}
              <section className="space-y-2.5" data-testid="briefing-archival-rescue">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Wand2 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      Archival Rescue Candidates ({briefing.archival_rescue_candidates.length})
                    </h3>
                  </div>
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                    Older or low-resolution favorites · originals always stay untouched
                  </span>
                </div>

                {briefing.archival_rescue_candidates.length === 0 ? (
                  <div className="p-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius text-[11px] text-[var(--mm-fg-muted)]">
                    No archival rescue candidates detected right now.
                  </div>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                    {briefing.archival_rescue_candidates.map((asset, idx) => {
                      const year = extractYear(asset.captured_at);
                      return (
                        <div
                          key={asset.id}
                          data-testid={`briefing-rescue-card-${asset.id}`}
                          className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius overflow-hidden flex flex-col"
                        >
                          <button
                            type="button"
                            onClick={() => {
                              onClose();
                              onOpenLoupeWithAssets(briefing.archival_rescue_candidates, idx);
                            }}
                            className="relative aspect-[16/10] w-full overflow-hidden bg-[var(--mm-bg-elevated)] cursor-pointer"
                          >
                            {asset.grid_url || asset.micro_url ? (
                              <img
                                src={asset.grid_url || asset.micro_url || ''}
                                alt={asset.filename}
                                className="w-full h-full object-cover hover:scale-105 transition-transform"
                              />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                {asset.filename}
                              </div>
                            )}
                            {year && (
                              <span className="absolute top-2 left-2 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-white rounded">
                                {year}
                              </span>
                            )}
                            {asset.width && asset.height && (
                              <span className="absolute top-2 right-2 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-[var(--mm-warning)] rounded">
                                {asset.width}×{asset.height}
                              </span>
                            )}
                          </button>

                          <div className="p-2.5 flex-1 flex flex-col justify-between gap-2">
                            <div className="min-w-0">
                              <div className="font-medium text-[var(--mm-fg)] truncate">
                                {asset.filename}
                              </div>
                              {(asset.scene_summary || asset.location_short) && (
                                <p className="text-[11px] text-[var(--mm-fg-muted)] truncate mt-0.5">
                                  {asset.scene_summary || asset.location_short}
                                </p>
                              )}
                            </div>

                            <button
                              type="button"
                              data-testid={`briefing-restore-btn-${asset.id}`}
                              onClick={() => {
                                onOpenCloudApproval({
                                  operationType: 'cloud_cleanup_nano',
                                  assets: [asset],
                                  instruction: ARCHIVAL_RESTORE_INSTRUCTION,
                                  attachLikenessRefs: true,
                                });
                              }}
                              className="w-full inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius transition-colors"
                            >
                              <Wand2 className="w-3.5 h-3.5" />
                              <span>Restore with Nano Banana 3</span>
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
