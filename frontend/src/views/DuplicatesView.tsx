import { useEffect, useState } from 'react';
import { Check, Copy, EyeOff, ShieldCheck, Slash } from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  DuplicateFilterType,
  DuplicatePairOut,
  DuplicateResolveAction,
} from '../api/types';

function formatBytes(bytes?: number | null): string {
  if (bytes === undefined || bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function pixels(asset: AssetSummary): number {
  return (asset.width ?? 0) * (asset.height ?? 0);
}

export function DuplicatesView() {
  const [filterType, setFilterType] = useState<DuplicateFilterType>('all');
  const [pairs, setPairs] = useState<DuplicatePairOut[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [resolvingId, setResolvingId] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    apiClient
      .getDuplicates({ type: filterType, limit: 50, offset: 0 })
      .then((res) => {
        if (!cancelled) {
          setPairs(res.items ?? []);
          setTotalCount(res.total_count ?? 0);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPairs([]);
          setTotalCount(0);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [filterType]);

  const handleResolve = async (pairId: number, action: DuplicateResolveAction) => {
    setResolvingId(pairId);
    try {
      await apiClient.resolveDuplicate(pairId, action);
      setPairs((prev) => prev.filter((p) => p.pair_id !== pairId));
      setTotalCount((c) => Math.max(0, c - 1));
    } finally {
      setResolvingId(null);
    }
  };

  const tabs: Array<{ id: DuplicateFilterType; label: string }> = [
    { id: 'all', label: 'All' },
    { id: 'exact', label: 'Exact' },
    { id: 'near', label: 'Near Duplicates' },
  ];

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="duplicates-view"
    >
      <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-1.5">
            <Copy className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">Duplicates Review</h1>
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {totalCount.toLocaleString()}
            </span>
          </div>

          <div className="flex items-center gap-1" role="tablist" aria-label="Duplicate type">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={filterType === tab.id}
                onClick={() => setFilterType(tab.id)}
                className={`px-2.5 py-1 text-[11px] font-medium mm-radius border ${
                  filterType === tab.id
                    ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>
      </header>

      {/* Non-Destructive Safety Banner */}
      <div className="shrink-0 px-4 py-2 border-b border-[var(--mm-success)]/30 bg-[var(--mm-success)]/10 text-xs text-[var(--mm-success)] flex items-center gap-2">
        <ShieldCheck className="w-4 h-4 shrink-0" />
        <span>
          Non-destructive review: hiding a duplicate only hides it in Mirrormere&apos;s catalog —
          original files in your photo folders are never deleted.
        </span>
      </div>

      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading duplicate candidates…
          </div>
        ) : pairs.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-2">
            <p className="text-sm font-medium">No unresolved duplicates</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Exact file copies and visually similar duplicate photos will appear here for safe
              side-by-side review.
            </p>
          </div>
        ) : (
          pairs.map((pair) => {
            const pPx = pixels(pair.primary_asset);
            const sPx = pixels(pair.secondary_asset);
            const primaryHigherRes = pPx > sPx && pPx > 0;
            const secondaryHigherRes = sPx > pPx && sPx > 0;

            return (
              <article
                key={pair.pair_id}
                data-testid={`duplicate-pair-${pair.pair_id}`}
                className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 mm-radius overflow-hidden"
              >
                <div className="px-3.5 py-2 border-b border-[var(--mm-border)]/70 flex items-center justify-between text-xs">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-1.5 py-0.5 text-[10px] font-mono-tabular uppercase rounded border ${
                        pair.pair_type === 'exact_duplicate'
                          ? 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                          : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      }`}
                    >
                      {pair.pair_type === 'exact_duplicate' ? 'Exact Copy' : 'Near Duplicate'}
                    </span>
                    {pair.distance !== undefined && pair.distance !== null && (
                      <span
                        title="Lower number means more visually identical (0 = exact copy)"
                        className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                      >
                        Similarity gap: {pair.distance}
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={resolvingId === pair.pair_id}
                      onClick={() => void handleResolve(pair.pair_id, 'hide_secondary')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius disabled:opacity-50"
                    >
                      <EyeOff className="w-3 h-3" />
                      <span>Hide Duplicate in Catalog</span>
                    </button>
                    <button
                      type="button"
                      disabled={resolvingId === pair.pair_id}
                      onClick={() => void handleResolve(pair.pair_id, 'keep_both')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-success)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      <Check className="w-3 h-3 text-[var(--mm-success)]" />
                      <span>Keep Both</span>
                    </button>
                    <button
                      type="button"
                      disabled={resolvingId === pair.pair_id}
                      onClick={() => void handleResolve(pair.pair_id, 'ignore_pair')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-radius disabled:opacity-50"
                    >
                      <Slash className="w-3 h-3" />
                      <span>Ignore Pair</span>
                    </button>
                  </div>
                </div>

                {/* Side-by-side Asset Comparison */}
                <div className="grid grid-cols-1 md:grid-cols-2 divide-y md:divide-y-0 md:divide-x divide-[var(--mm-border)]/70">
                  {[
                    {
                      role: 'Primary (Kept)',
                      asset: pair.primary_asset,
                      higherRes: primaryHigherRes,
                    },
                    {
                      role: 'Duplicate Candidate',
                      asset: pair.secondary_asset,
                      higherRes: secondaryHigherRes,
                    },
                  ].map((side) => (
                    <div key={side.role} className="p-3.5 flex gap-3 items-start">
                      <div className="w-28 h-28 shrink-0 overflow-hidden mm-radius border border-[var(--mm-border)] bg-[var(--mm-bg)]">
                        {side.asset.grid_url || side.asset.micro_url ? (
                          <img
                            src={side.asset.grid_url || side.asset.micro_url || ''}
                            alt={side.asset.filename}
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            No preview
                          </div>
                        )}
                      </div>

                      <div className="min-w-0 flex-1 space-y-1 text-xs">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] font-semibold">
                            {side.role}
                          </span>
                          {side.higherRes && (
                            <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]">
                              Higher resolution
                            </span>
                          )}
                        </div>
                        <div className="font-medium truncate">{side.asset.filename}</div>
                        <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] break-all">
                          {side.asset.rel_path}
                        </div>
                        <div className="flex items-center gap-3 pt-1 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          <span>
                            {side.asset.width && side.asset.height
                              ? `${side.asset.width} × ${side.asset.height}`
                              : '—'}
                          </span>
                          <span>{formatBytes(side.asset.file_size ?? side.asset.byte_size)}</span>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </article>
            );
          })
        )}
      </div>
    </div>
  );
}
