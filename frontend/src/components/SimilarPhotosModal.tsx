import { useEffect, useState } from 'react';
import { Clock, Images, Sparkles, X } from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, SimilarAssetItem } from '../api/types';

interface SimilarPhotosModalProps {
  open: boolean;
  sourceAsset: AssetSummary | null;
  onClose: () => void;
  onOpenAsset: (assets: AssetSummary[], index: number) => void;
}

function formatSimilarityPct(sim: number): number {
  if (!Number.isFinite(sim)) return 0;
  const pct = sim <= 1 ? sim * 100 : sim;
  return Math.max(0, Math.min(100, Math.round(pct)));
}

function formatShortDate(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  });
}

export function SimilarPhotosModal({
  open,
  sourceAsset,
  onClose,
  onOpenAsset,
}: SimilarPhotosModalProps) {
  const [excludeSameDay, setExcludeSameDay] = useState(false);
  const [items, setItems] = useState<SimilarAssetItem[]>([]);
  const [queryMs, setQueryMs] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !sourceAsset) return;
    let cancelled = false;
    setLoading(true);
    setError(null);

    apiClient
      .getSimilarAssets(sourceAsset.id, {
        limit: 50,
        exclude_same_day: excludeSameDay,
      })
      .then((res) => {
        if (cancelled) return;
        setItems(res.items ?? []);
        setQueryMs(typeof res.query_ms === 'number' ? res.query_ms : null);
      })
      .catch((err) => {
        if (cancelled) return;
        setItems([]);
        setQueryMs(null);
        setError(`Could not find similar photos: ${String(err)}`);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, sourceAsset?.id, excludeSameDay]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, onClose]);

  if (!open || !sourceAsset) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Visually Similar Photos"
      data-testid="similar-photos-modal"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl h-[min(760px,88vh)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-9 h-9 rounded overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] shrink-0">
              {sourceAsset.micro_url || sourceAsset.grid_url ? (
                <img
                  src={sourceAsset.micro_url || sourceAsset.grid_url || ''}
                  alt={sourceAsset.filename}
                  className="w-full h-full object-cover"
                />
              ) : (
                <div className="w-full h-full flex items-center justify-center text-[var(--mm-fg-muted)]">
                  <Images className="w-4 h-4" />
                </div>
              )}
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <Sparkles className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                <h2 className="text-sm font-semibold text-[var(--mm-fg)]">
                  Visually Similar Photos
                </h2>
                {queryMs !== null && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                    <Clock className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                    {queryMs.toFixed(1)} ms
                  </span>
                )}
              </div>
              <p className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                Matching visual look &amp; composition of {sourceAsset.filename}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            <label className="inline-flex items-center gap-1.5 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={excludeSameDay}
                onChange={(e) => setExcludeSameDay(e.target.checked)}
                aria-label="Hide same-day shots"
                className="w-3.5 h-3.5 accent-[var(--mm-accent)]"
              />
              <span>Hide same-day shots</span>
            </label>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close visually similar photos"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4">
          {error ? (
            <div className="p-3 border border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)] mm-radius">
              {error}
            </div>
          ) : loading ? (
            <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-5 gap-2.5">
              {Array.from({ length: 10 }).map((_, i) => (
                <div
                  key={i}
                  className="aspect-square bg-[var(--mm-bg)] animate-pulse mm-radius border border-[var(--mm-border)]/50"
                />
              ))}
            </div>
          ) : items.length === 0 ? (
            <div className="max-w-md mx-auto mt-14 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius text-center space-y-2">
              <p className="text-sm font-medium text-[var(--mm-fg)]">
                No visually similar photos found
              </p>
              <p className="text-xs text-[var(--mm-fg-muted)] leading-relaxed">
                {excludeSameDay
                  ? 'Try turning off "Hide same-day shots" to see photos taken on the same day.'
                  : 'Visual search indexing runs privately in the background. Check Background Tasks if your library is still indexing.'}
              </p>
            </div>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-2.5">
              {items.map((item, idx) => {
                const pct = formatSimilarityPct(item.similarity);
                const thumb = item.grid_url || item.micro_url;
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-testid={`similar-photo-tile-${item.id}`}
                    onClick={() => {
                      onOpenAsset(items, idx);
                      onClose();
                    }}
                    className="group relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-left transition-colors"
                  >
                    {thumb ? (
                      <img
                        src={thumb}
                        alt={item.filename}
                        loading="lazy"
                        className="w-full h-full object-cover transition-transform duration-150 group-hover:scale-[1.03]"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] px-2 truncate">
                        {item.filename}
                      </div>
                    )}

                    {/* Similarity % Badge */}
                    <span
                      data-testid={`similar-score-${item.id}`}
                      className="absolute top-1.5 right-1.5 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded bg-black/80 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40 shadow"
                    >
                      {pct}%
                    </span>

                    {/* Bottom Info */}
                    <div className="absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/85 via-black/45 to-transparent">
                      <div className="text-[10px] text-white/95 truncate font-medium">
                        {item.location_short || item.filename}
                      </div>
                      {item.captured_at && (
                        <div className="text-[9px] font-mono-tabular text-white/70">
                          {formatShortDate(item.captured_at)}
                        </div>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
