import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Loader2,
  Palette,
  Search,
  Sparkles,
  Star,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { studioApi } from '../api/studio';
import type { AssetSummary, LutInfoOut } from '../api/types';

export interface ReferenceLookModalProps {
  open: boolean;
  sourceAsset: AssetSummary;
  onClose: () => void;
  onLookMatched: (lut: LutInfoOut, strength: number) => void;
}

type BrowseTab = 'favorites' | 'library';

function thumbUrl(asset: AssetSummary): string {
  return asset.grid_url || asset.micro_url || `/media/proxy/${asset.id}/grid_640`;
}

function defaultLookNameFor(asset: AssetSummary): string {
  const stem = asset.filename.replace(/\.[^.]+$/, '');
  return `Match: ${stem}`;
}

export function ReferenceLookModal({
  open,
  sourceAsset,
  onClose,
  onLookMatched,
}: ReferenceLookModalProps) {
  const [tab, setTab] = useState<BrowseTab>('favorites');
  const [query, setQuery] = useState('');
  const [candidates, setCandidates] = useState<AssetSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedRef, setSelectedRef] = useState<AssetSummary | null>(null);
  const [lookName, setLookName] = useState('');
  const [userEditedName, setUserEditedName] = useState(false);
  const [strengthPct, setStrengthPct] = useState<number>(85);
  const [matching, setMatching] = useState(false);
  const [matchError, setMatchError] = useState<string | null>(null);

  const loadCandidates = useCallback(
    async (activeTab: BrowseTab, searchTerm: string) => {
      setLoading(true);
      setLoadError(null);
      try {
        const trimmed = searchTerm.trim();
        let items: AssetSummary[] = [];
        if (trimmed) {
          const res = await apiClient.search({ q: trimmed, limit: 48 });
          items = res.items ?? [];
        } else if (activeTab === 'favorites') {
          const favRes = await apiClient.getAssets({ min_rating: 4, limit: 48 });
          items = favRes.items ?? [];
          if (items.length === 0) {
            const fallbackRes = await apiClient.getAssets({ limit: 48 });
            items = fallbackRes.items ?? [];
          }
        } else {
          const res = await apiClient.getAssets({ limit: 48 });
          items = res.items ?? [];
        }
        const filtered = items.filter((a) => a.media_type === 'photo' && a.id !== sourceAsset.id);
        setCandidates(filtered);
      } catch (err) {
        setCandidates([]);
        setLoadError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoading(false);
      }
    },
    [sourceAsset.id],
  );

  useEffect(() => {
    if (!open) return;
    setTab('favorites');
    setQuery('');
    setSelectedRef(null);
    setLookName('');
    setUserEditedName(false);
    setStrengthPct(85);
    setMatching(false);
    setMatchError(null);
    void loadCandidates('favorites', '');
  }, [open, sourceAsset.id, loadCandidates]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleSelectReference = (asset: AssetSummary) => {
    setSelectedRef(asset);
    setMatchError(null);
    if (!userEditedName) {
      setLookName(defaultLookNameFor(asset));
    }
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void loadCandidates(tab, query);
  };

  const handleTabSwitch = (nextTab: BrowseTab) => {
    setTab(nextTab);
    setQuery('');
    void loadCandidates(nextTab, '');
  };

  const handleExtractAndMatch = async () => {
    if (!selectedRef || matching) return;
    setMatching(true);
    setMatchError(null);
    const strength = Math.max(0, Math.min(1, strengthPct / 100));
    const finalName = lookName.trim() || defaultLookNameFor(selectedRef);
    try {
      const lut = await studioApi.matchReferenceLut({
        source_asset_id: sourceAsset.id,
        reference_asset_id: selectedRef.id,
        name: finalName,
        strength,
        apply_to_source: false,
      });
      onLookMatched(lut, strength);
      onClose();
    } catch (err) {
      setMatchError(err instanceof Error ? err.message : String(err));
    } finally {
      setMatching(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Match Reference Photo Look"
      data-testid="reference-look-modal"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl max-h-[90vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs text-[var(--mm-fg)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/80 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <span className="w-7 h-7 rounded-lg bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/45 text-[var(--mm-accent)] flex items-center justify-center shrink-0">
              <Palette className="w-4 h-4" />
            </span>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold tracking-tight text-[var(--mm-fg)]">
                Match Reference Photo Look
              </h2>
              <p className="text-[11px] text-[var(--mm-fg-muted)] truncate">
                Extract a local 32³ OKLab 3D LUT from any photo in your library and apply it live at 120fps.
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close Match Reference Photo"
            data-testid="reference-look-close-btn"
            className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] mm-radius shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        </header>

        {/* Source -> Reference Pair Preview + Controls */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/45 grid grid-cols-1 md:grid-cols-12 gap-3 items-center">
          <div className="md:col-span-5 flex items-center gap-2">
            <div className="flex-1 min-w-0 flex items-center gap-2 p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
              <img
                src={thumbUrl(sourceAsset)}
                alt={sourceAsset.filename}
                className="w-12 h-9 object-cover rounded shrink-0 bg-black/50"
              />
              <div className="min-w-0">
                <div className="text-[9px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Current Photo
                </div>
                <div className="font-mono-tabular text-[11px] font-medium truncate">
                  {sourceAsset.filename}
                </div>
              </div>
            </div>

            <ArrowRight className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />

            <div className="flex-1 min-w-0 flex items-center gap-2 p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
              {selectedRef ? (
                <>
                  <img
                    src={thumbUrl(selectedRef)}
                    alt={selectedRef.filename}
                    className="w-12 h-9 object-cover rounded shrink-0 bg-black/50"
                  />
                  <div className="min-w-0">
                    <div className="text-[9px] uppercase tracking-wider text-[var(--mm-accent)]">
                      Reference Look
                    </div>
                    <div
                      data-testid="reference-look-selected-name"
                      className="font-mono-tabular text-[11px] font-medium truncate"
                    >
                      {selectedRef.filename}
                    </div>
                  </div>
                </>
              ) : (
                <div className="text-[11px] text-[var(--mm-fg-muted)] py-1.5 px-1">
                  Pick a reference photo below…
                </div>
              )}
            </div>
          </div>

          <div className="md:col-span-7 grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <label className="block space-y-1">
              <span className="text-[10px] uppercase tracking-wider font-semibold text-[var(--mm-fg-muted)]">
                Look Name
              </span>
              <input
                type="text"
                value={lookName}
                onChange={(e) => {
                  setLookName(e.target.value);
                  setUserEditedName(true);
                }}
                placeholder="e.g. Kyoto Autumn Film"
                aria-label="Look Name"
                data-testid="reference-look-name-input"
                className="w-full h-8 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
            </label>

            <label className="block space-y-1">
              <div className="flex items-center justify-between text-[10px] uppercase tracking-wider font-semibold text-[var(--mm-fg-muted)]">
                <span>Match Strength</span>
                <span
                  data-testid="reference-look-strength-value"
                  className="font-mono-tabular text-[var(--mm-fg)]"
                >
                  {strengthPct}%
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={100}
                step={1}
                value={strengthPct}
                onChange={(e) => setStrengthPct(Number(e.target.value))}
                aria-label="Match Strength"
                data-testid="reference-look-strength-slider"
                className="w-full h-8 accent-[var(--mm-accent)]"
              />
            </label>
          </div>
        </div>

        {/* Search & Filter Bar */}
        <div className="shrink-0 px-4 py-2.5 border-b border-[var(--mm-border)] flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius overflow-hidden">
            <button
              type="button"
              data-testid="reference-look-tab-favorites"
              aria-pressed={tab === 'favorites'}
              onClick={() => handleTabSwitch('favorites')}
              className={`inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium transition-colors ${
                tab === 'favorites'
                  ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Star className="w-3 h-3" />
              <span>Top-Rated Favorites</span>
            </button>
            <button
              type="button"
              data-testid="reference-look-tab-library"
              aria-pressed={tab === 'library'}
              onClick={() => handleTabSwitch('library')}
              className={`px-2.5 py-1 text-[11px] font-medium transition-colors ${
                tab === 'library'
                  ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <span>All Library</span>
            </button>
          </div>

          <form onSubmit={handleSearchSubmit} className="flex items-center gap-1.5 flex-1 max-w-sm">
            <div className="relative flex-1">
              <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search library (e.g. golden hour, Kyoto, film)…"
                aria-label="Search reference photos"
                data-testid="reference-look-search-input"
                className="w-full h-7 pl-8 pr-2.5 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
            </div>
            <button
              type="submit"
              data-testid="reference-look-search-btn"
              className="h-7 px-2.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              Search
            </button>
          </form>
        </div>

        {/* Reference Photo Grid */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {(loadError || matchError) && (
            <div
              data-testid="reference-look-error"
              className="flex items-center gap-2 px-3 py-2 text-xs border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
            >
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              <span>{matchError || loadError}</span>
            </div>
          )}

          {loading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
              <Loader2 className="w-4 h-4 animate-spin text-[var(--mm-accent)]" />
              <span>Loading reference photos…</span>
            </div>
          ) : candidates.length === 0 ? (
            <div className="py-12 text-center text-xs text-[var(--mm-fg-muted)]">
              No matching photos found. Try a different search or switch to All Library.
            </div>
          ) : (
            <div
              data-testid="reference-look-grid"
              className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5"
            >
              {candidates.map((asset) => {
                const isSelected = selectedRef?.id === asset.id;
                return (
                  <button
                    key={asset.id}
                    type="button"
                    data-testid={`reference-look-item-${asset.id}`}
                    aria-pressed={isSelected}
                    onClick={() => handleSelectReference(asset)}
                    className={`group text-left overflow-hidden mm-radius border transition-all bg-[var(--mm-bg)] ${
                      isSelected
                        ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70'
                        : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60'
                    }`}
                  >
                    <div className="relative aspect-[4/3] w-full overflow-hidden bg-black/50">
                      <img
                        src={thumbUrl(asset)}
                        alt={asset.filename}
                        className="w-full h-full object-cover"
                      />
                      {isSelected && (
                        <span className="absolute top-1.5 right-1.5 w-5 h-5 rounded-full bg-[var(--mm-accent)] text-[#11121a] flex items-center justify-center shadow">
                          <Check className="w-3 h-3" />
                        </span>
                      )}
                      {asset.rating > 0 && (
                        <span className="absolute bottom-1.5 right-1.5 inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[9px] font-mono-tabular bg-black/75 text-amber-300 rounded">
                          <Star className="w-2.5 h-2.5 fill-amber-300" />
                          <span>{asset.rating}</span>
                        </span>
                      )}
                    </div>
                    <div className="p-2 space-y-0.5">
                      <div className="font-mono-tabular text-[11px] font-medium truncate text-[var(--mm-fg)]">
                        {asset.filename}
                      </div>
                      {(asset.location_short || asset.scene_summary) && (
                        <div className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                          {asset.location_short || asset.scene_summary}
                        </div>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Footer CTA */}
        <footer className="shrink-0 px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/75 flex items-center justify-between gap-2">
          <span className="text-[11px] text-[var(--mm-fg-muted)]">
            Color grading transfers tone &amp; OKLab chromaticity non-destructively into a reusable 3D LUT.
          </span>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
            >
              Cancel
            </button>
            <button
              type="button"
              data-testid="reference-look-extract-btn"
              disabled={!selectedRef || matching}
              onClick={() => void handleExtractAndMatch()}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
            >
              {matching ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Extracting 3D LUT…</span>
                </>
              ) : (
                <>
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>Extract &amp; Match Look</span>
                </>
              )}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
