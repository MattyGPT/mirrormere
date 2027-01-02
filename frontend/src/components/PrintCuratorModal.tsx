import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowLeftRight,
  Check,
  Cloud,
  Cpu,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Wand2,
  X,
} from 'lucide-react';
import {
  printProxyUrl,
  printStudioApi,
  type PrintCurateEngine,
  type PrintCuratePick,
  type PrintCurateRequest,
  type PrintCurateResponse,
  type PrintCurateRunnerUp,
} from '../api/printStudio';
import type { CollectionOut } from '../api/types';
import { formatCloudProvider, formatSpreadTemplate } from '../utils/labels';
import { Dialog } from './Dialog';

export interface PrintCuratorModalProps {
  open: boolean;
  mode: 'book' | 'calendar';
  projectId: number;
  projectTitle: string;
  collections?: CollectionOut[];
  defaultCollectionId?: number | null;
  defaultYear?: number | null;
  includeLiturgical?: boolean;
  cloudProvider?: string | null;
  onClose: () => void;
  onApplied: (
    response: PrintCurateResponse,
    effectivePicks: PrintCuratePick[],
  ) => void | Promise<void>;
}

const STARTER_PROMPTS = [
  'Year in Review — best family candid moments',
  'Seasonal Outdoor Adventures',
  'Documentary Highlights & Portraits',
  'Milestones & Celebrations',
] as const;

const MONTH_NAMES = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
] as const;

function formatPickSlotLabel(pick: PrintCuratePick, mode: 'book' | 'calendar'): string {
  if (pick.slot_key === 'cover') return 'Cover Hero';
  if (mode === 'calendar' && pick.month && pick.month >= 1 && pick.month <= 12) {
    const monthName = MONTH_NAMES[pick.month - 1] ?? `Month ${pick.month}`;
    return pick.year ? `${monthName} ${pick.year}` : monthName;
  }
  if (pick.spread_index != null) {
    const tpl = pick.template ? ` · ${formatSpreadTemplate(pick.template)}` : '';
    return `Spread #${pick.spread_index + 1}${tpl}`;
  }
  return pick.slot_key;
}

export function PrintCuratorModal({
  open,
  mode,
  projectId,
  projectTitle,
  collections = [],
  defaultCollectionId = null,
  defaultYear = null,
  includeLiturgical = false,
  cloudProvider = null,
  onClose,
  onApplied,
}: PrintCuratorModalProps) {
  const [engine, setEngine] = useState<PrintCurateEngine>('local');
  const [prompt, setPrompt] = useState('');
  const [collectionId, setCollectionId] = useState<string>(
    defaultCollectionId != null ? String(defaultCollectionId) : '',
  );
  const [yearFilter, setYearFilter] = useState<string>(
    defaultYear != null ? String(defaultYear) : '',
  );
  const [minRating, setMinRating] = useState<number>(0);
  const [targetSpreads, setTargetSpreads] = useState<number>(10);
  const [excludeClutter, setExcludeClutter] = useState(true);
  const [excludeBlinks, setExcludeBlinks] = useState(true);
  const [excludeScans, setExcludeScans] = useState(true);
  const [pseudonymizePeople, setPseudonymizePeople] = useState(true);

  const [preview, setPreview] = useState<PrintCurateResponse | null>(null);
  const [editablePicks, setEditablePicks] = useState<PrintCuratePick[]>([]);
  const [swappedKeys, setSwappedKeys] = useState<Set<string>>(() => new Set());
  const [generating, setGenerating] = useState(false);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setPreview(null);
    setEditablePicks([]);
    setSwappedKeys(new Set());
    setCollectionId(defaultCollectionId != null ? String(defaultCollectionId) : '');
    setYearFilter(defaultYear != null ? String(defaultYear) : '');
  }, [open, projectId, defaultCollectionId, defaultYear]);

  const buildPayload = (apply: boolean): PrintCurateRequest => {
    const parsedYear = yearFilter.trim() ? Number(yearFilter.trim()) : null;
    const payload: PrintCurateRequest = {
      prompt: prompt.trim() || undefined,
      engine,
      collection_id: collectionId ? Number(collectionId) : null,
      year: parsedYear && Number.isFinite(parsedYear) ? parsedYear : null,
      min_rating: minRating > 0 ? minRating : null,
      exclude_clutter: excludeClutter,
      exclude_blinks: excludeBlinks,
      exclude_scans: excludeScans,
      apply,
    };
    if (mode === 'book') {
      payload.target_spreads = Math.min(40, Math.max(2, Math.trunc(targetSpreads || 10)));
    } else {
      payload.include_liturgical = includeLiturgical;
    }
    if (engine === 'cloud') {
      payload.pseudonymize_people = pseudonymizePeople;
    }
    if (apply && swappedKeys.size > 0) {
      const overrides: Record<string, number> = {};
      for (const p of editablePicks) {
        if (swappedKeys.has(p.slot_key)) {
          overrides[p.slot_key] = p.asset_id;
        }
      }
      if (Object.keys(overrides).length > 0) {
        payload.selected_overrides = overrides;
      }
    }
    return payload;
  };

  const handleGeneratePreview = async () => {
    setGenerating(true);
    setError(null);
    try {
      const payload = buildPayload(false);
      const res =
        mode === 'book'
          ? await printStudioApi.curateBook(projectId, payload)
          : await printStudioApi.curateCalendar(projectId, payload);
      setPreview(res);
      setEditablePicks(res.picks.map((p) => ({ ...p, runner_ups: [...(p.runner_ups ?? [])] })));
      setSwappedKeys(new Set());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(false);
    }
  };

  const handleSwapRunnerUp = (slotKey: string, runnerUp: PrintCurateRunnerUp) => {
    setEditablePicks((prev) =>
      prev.map((pick) => {
        if (pick.slot_key !== slotKey) return pick;
        const previousAsRunnerUp: PrintCurateRunnerUp = {
          asset_id: pick.asset_id,
          score: pick.score,
          rationale: pick.rationale,
        };
        const remainingRunnerUps = pick.runner_ups.filter(
          (ru) => ru.asset_id !== runnerUp.asset_id,
        );
        return {
          ...pick,
          asset_id: runnerUp.asset_id,
          score: runnerUp.score,
          rationale: runnerUp.rationale || pick.rationale,
          runner_ups: [previousAsRunnerUp, ...remainingRunnerUps],
        };
      }),
    );
    setSwappedKeys((prev) => {
      const next = new Set(prev);
      next.add(slotKey);
      return next;
    });
  };

  const handleApply = async () => {
    setApplying(true);
    setError(null);
    try {
      const payload = buildPayload(true);
      const res =
        mode === 'book'
          ? await printStudioApi.curateBook(projectId, payload)
          : await printStudioApi.curateCalendar(projectId, payload);

      // Merge any user-swapped runner-ups onto the applied picks so callers always honor swaps
      const overrideMap = new Map<string, PrintCuratePick>();
      for (const p of editablePicks) {
        overrideMap.set(p.slot_key, p);
      }
      const effectivePicks = (res.picks?.length ? res.picks : editablePicks).map((pick) => {
        const edited = overrideMap.get(pick.slot_key);
        if (edited && swappedKeys.has(pick.slot_key)) {
          return {
            ...pick,
            asset_id: edited.asset_id,
            score: edited.score,
            rationale: edited.rationale,
            runner_ups: edited.runner_ups,
          };
        }
        return edited ? { ...pick, runner_ups: edited.runner_ups } : pick;
      });

      await onApplied(res, effectivePicks);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  };

  const cloudLabel = formatCloudProvider(cloudProvider);

  return (
    <Dialog
      open={open}
      onClose={onClose}
      ariaLabel={mode === 'book' ? 'AI Photo Book Curator' : 'AI Calendar Curator'}
      testId="print-curator-modal"
      className="w-full max-w-4xl max-h-[88vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] shadow-2xl mm-radius overflow-hidden"
    >
      {/* Header */}
      <div className="shrink-0 px-5 py-3.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="w-8 h-8 rounded-md bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center shrink-0">
            <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
          </div>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold truncate">
              AI Print Curator — {mode === 'book' ? 'Photo Book' : 'Photo Calendar'}
            </h2>
            <p className="text-[11px] text-[var(--mm-fg-muted)] truncate">
              {projectTitle} · {preview ? 'Step 2 of 2: Review Picks & Swap Runner-Ups' : 'Step 1 of 2: Describe Your Story & Guardrails'}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close AI Print Curator"
          className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
        {error && (
          <div
            role="alert"
            data-testid="print-curator-error"
            className="p-3 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius flex items-start gap-2"
          >
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{error}</span>
          </div>
        )}

        {!preview ? (
          <>
            {/* Engine Selector */}
            <div className="space-y-1.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Curation Engine
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <button
                  type="button"
                  data-testid="curator-engine-local"
                  aria-pressed={engine === 'local'}
                  onClick={() => setEngine('local')}
                  className={`p-3 text-left border mm-radius transition-colors flex items-start gap-2.5 ${
                    engine === 'local'
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                  }`}
                >
                  <Cpu
                    className={`w-4 h-4 shrink-0 mt-0.5 ${
                      engine === 'local' ? 'text-[var(--mm-accent)]' : 'text-[var(--mm-fg-muted)]'
                    }`}
                  />
                  <div className="space-y-0.5">
                    <div className="font-semibold text-[var(--mm-fg)]">
                      Local Smarts (Private &amp; Offline)
                    </div>
                    <div className="text-[11px] text-[var(--mm-fg-muted)]">
                      Free, 100% on-device CLIP/VLM ranking + diversity balancing + optional local LLM.
                    </div>
                  </div>
                </button>

                <button
                  type="button"
                  data-testid="curator-engine-cloud"
                  aria-pressed={engine === 'cloud'}
                  onClick={() => setEngine('cloud')}
                  className={`p-3 text-left border mm-radius transition-colors flex items-start gap-2.5 ${
                    engine === 'cloud'
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                  }`}
                >
                  <Cloud
                    className={`w-4 h-4 shrink-0 mt-0.5 ${
                      engine === 'cloud' ? 'text-[var(--mm-accent)]' : 'text-[var(--mm-fg-muted)]'
                    }`}
                  />
                  <div className="space-y-0.5">
                    <div className="font-semibold text-[var(--mm-fg)]">
                      Cloud AI Director ({cloudLabel})
                    </div>
                    <div className="text-[11px] text-[var(--mm-fg-muted)]">
                      Curates from up to 250 pre-filtered candidates with rich editorial sequencing &amp; captions.
                    </div>
                  </div>
                </button>
              </div>

              {engine === 'cloud' && (
                <label className="inline-flex items-center gap-2 pt-1 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="curator-pseudonymize-checkbox"
                    checked={pseudonymizePeople}
                    onChange={(e) => setPseudonymizePeople(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Pseudonymize people names before sending to Cloud AI (Person_A, Person_B)</span>
                </label>
              )}
            </div>

            {/* Natural Prompt + Starter Chips */}
            <div className="space-y-2">
              <label className="block space-y-1">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Curation Prompt
                </span>
                <textarea
                  rows={3}
                  data-testid="curator-prompt-input"
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  placeholder={
                    mode === 'calendar'
                      ? 'e.g. Seasonal outdoor adventures and warm family candids matching each month of the year…'
                      : 'e.g. Tell a cohesive visual story of our autumn trip with hero landscapes and candid portraits…'
                  }
                  className="w-full p-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius resize-none text-xs"
                />
              </label>

              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[10px] text-[var(--mm-fg-muted)] mr-1">Starter prompts:</span>
                {STARTER_PROMPTS.map((chip) => (
                  <button
                    key={chip}
                    type="button"
                    onClick={() => setPrompt(chip)}
                    className="px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
                  >
                    {chip}
                  </button>
                ))}
              </div>
            </div>

            {/* Scope Controls */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-1">
              <label className="space-y-1">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                  Source Collection
                </span>
                <select
                  aria-label="Source Collection"
                  data-testid="curator-collection-select"
                  value={collectionId}
                  onChange={(e) => setCollectionId(e.target.value)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                >
                  <option value="">All Library Photos</option>
                  {collections.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name} ({c.asset_count})
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                  Year Filter
                </span>
                <input
                  type="number"
                  aria-label="Year Filter"
                  data-testid="curator-year-input"
                  min={1990}
                  max={2040}
                  value={yearFilter}
                  onChange={(e) => setYearFilter(e.target.value)}
                  placeholder="Any year"
                  className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>

              <label className="space-y-1">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                  Minimum Rating
                </span>
                <select
                  aria-label="Minimum Rating"
                  data-testid="curator-min-rating-select"
                  value={minRating}
                  onChange={(e) => setMinRating(Number(e.target.value))}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                >
                  <option value={0}>Any rating</option>
                  <option value={3}>3+ stars</option>
                  <option value={4}>4+ stars</option>
                  <option value={5}>5 stars only</option>
                </select>
              </label>

              {mode === 'book' && (
                <label className="space-y-1">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                    Target Spreads
                  </span>
                  <input
                    type="number"
                    aria-label="Target Spreads"
                    data-testid="curator-target-spreads-input"
                    min={2}
                    max={40}
                    value={targetSpreads}
                    onChange={(e) => setTargetSpreads(Number(e.target.value))}
                    className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                </label>
              )}
            </div>

            {/* Quality Guardrails */}
            <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius space-y-2">
              <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                <ShieldCheck className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                <span>Quality Guardrails</span>
              </div>
              <div className="flex flex-wrap items-center gap-4">
                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="curator-guardrail-clutter"
                    checked={excludeClutter}
                    onChange={(e) => setExcludeClutter(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Exclude blurry/clutter</span>
                </label>

                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="curator-guardrail-blinks"
                    checked={excludeBlinks}
                    onChange={(e) => setExcludeBlinks(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Exclude blinking faces</span>
                </label>

                <label className="inline-flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    data-testid="curator-guardrail-scans"
                    checked={excludeScans}
                    onChange={(e) => setExcludeScans(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Exclude screenshots &amp; scans</span>
                </label>
              </div>
            </div>
          </>
        ) : (
          /* Step 2: Preview & Runner-Up Swap Review */
          <div className="space-y-4" data-testid="curator-preview-step">
            <div className="p-3.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/8 mm-radius flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1 min-w-0 flex-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-sm font-semibold text-[var(--mm-fg)]">
                    {preview.title_suggestion || projectTitle}
                  </span>
                  <span className="px-2 py-0.5 text-[10px] font-mono-tabular rounded-full border border-[var(--mm-accent)]/50 bg-[var(--mm-bg)] text-[var(--mm-accent)]">
                    {preview.engine_used === 'cloud' ? 'Cloud AI' : 'Local Smarts'} · {preview.model_name}
                  </span>
                  <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                    {editablePicks.length} picks from {preview.candidate_count} candidates
                  </span>
                </div>
                {preview.narrative_summary && (
                  <p className="text-xs text-[var(--mm-fg-muted)]">{preview.narrative_summary}</p>
                )}
              </div>
              <button
                type="button"
                disabled={generating}
                onClick={() => void handleGeneratePreview()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius shrink-0"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${generating ? 'animate-spin' : ''}`} />
                <span>Regenerate</span>
              </button>
            </div>

            {editablePicks.length === 0 ? (
              <div className="py-10 text-center text-[var(--mm-fg-muted)] border border-dashed border-[var(--mm-border)] mm-radius">
                No matching candidate photos passed your filters. Try relaxing the year, rating, or guardrails.
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {editablePicks.map((pick) => {
                  const isSwapped = swappedKeys.has(pick.slot_key);
                  return (
                    <div
                      key={pick.slot_key}
                      data-testid={`curator-pick-${pick.slot_key}`}
                      className={`p-3 border mm-radius bg-[var(--mm-bg)]/75 flex flex-col gap-2.5 ${
                        isSwapped
                          ? 'border-[var(--mm-accent)]'
                          : 'border-[var(--mm-border)]'
                      }`}
                    >
                      <div className="flex items-start gap-3">
                        <div className="w-24 h-20 rounded overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shrink-0 relative">
                          <img
                            src={printProxyUrl(pick.asset_id, 'grid_640')}
                            alt={pick.title || formatPickSlotLabel(pick, mode)}
                            onError={(e) => {
                              const img = e.currentTarget;
                              if (!img.dataset.fallback) {
                                img.dataset.fallback = '1';
                                img.src = printProxyUrl(pick.asset_id, 'micro_320');
                              }
                            }}
                            className="w-full h-full object-cover"
                          />
                          <span className="absolute bottom-1 right-1 px-1 py-0.2 rounded bg-black/75 text-[9px] font-mono-tabular text-white">
                            #{pick.asset_id}
                          </span>
                        </div>

                        <div className="flex-1 min-w-0 space-y-1">
                          <div className="flex items-center justify-between gap-1.5">
                            <span className="font-semibold text-xs text-[var(--mm-fg)] truncate">
                              {formatPickSlotLabel(pick, mode)}
                            </span>
                            <div className="flex items-center gap-1 shrink-0">
                              {isSwapped && (
                                <span
                                  data-testid={`curator-swapped-badge-${pick.slot_key}`}
                                  className="px-1.5 py-0.5 text-[9px] font-semibold rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]"
                                >
                                  Swapped
                                </span>
                              )}
                              <span className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                                {pick.score.toFixed(2)}
                              </span>
                            </div>
                          </div>

                          {pick.title && (
                            <div className="text-[11px] font-medium text-[var(--mm-fg)] truncate">
                              {pick.title}
                            </div>
                          )}

                          {/* Why this shot? rationale badge */}
                          <div
                            data-testid={`curator-rationale-${pick.slot_key}`}
                            className="inline-flex items-start gap-1 px-2 py-1 rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/80 text-[10px] text-[var(--mm-fg-muted)]"
                          >
                            <Sparkles className="w-3 h-3 text-[var(--mm-accent)] shrink-0 mt-0.5" />
                            <span>
                              <strong className="text-[var(--mm-fg)]">Why this shot?</strong>{' '}
                              {pick.rationale}
                            </span>
                          </div>
                        </div>
                      </div>

                      {/* 1-Click Swap with Runner-Up Selector */}
                      {pick.runner_ups && pick.runner_ups.length > 0 && (
                        <div className="pt-2 border-t border-[var(--mm-border)]/70 space-y-1.5">
                          <div className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                            <ArrowLeftRight className="w-3 h-3" />
                            <span>Swap with Runner-Up</span>
                          </div>
                          <div className="flex items-center gap-1.5 flex-wrap">
                            {pick.runner_ups.slice(0, 4).map((ru) => (
                              <button
                                key={ru.asset_id}
                                type="button"
                                data-testid={`curator-swap-${pick.slot_key}-${ru.asset_id}`}
                                title={`Swap in photo #${ru.asset_id}: ${ru.rationale}`}
                                onClick={() => handleSwapRunnerUp(pick.slot_key, ru)}
                                className="inline-flex items-center gap-1.5 pr-2 pl-1 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius transition-colors group"
                              >
                                <img
                                  src={printProxyUrl(ru.asset_id, 'micro_320')}
                                  alt={`Runner-up #${ru.asset_id}`}
                                  className="w-7 h-7 rounded-sm object-cover shrink-0"
                                />
                                <span className="text-[10px] text-[var(--mm-fg-muted)] group-hover:text-[var(--mm-fg)] font-mono-tabular">
                                  Swap #{ru.asset_id}
                                </span>
                              </button>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="shrink-0 px-5 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-between gap-2 text-xs">
        {preview ? (
          <>
            <button
              type="button"
              onClick={() => setPreview(null)}
              disabled={applying}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Edit Prompt &amp; Scope</span>
            </button>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                disabled={applying}
                className="px-3 py-1.5 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="curator-apply-btn"
                disabled={applying || editablePicks.length === 0}
                onClick={() => void handleApply()}
                className="inline-flex items-center gap-1.5 px-4 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                <Check className="w-3.5 h-3.5" />
                <span>
                  {applying
                    ? 'Applying…'
                    : mode === 'book'
                      ? 'Apply to Book'
                      : 'Apply to Calendar'}
                </span>
              </button>
            </div>
          </>
        ) : (
          <>
            <span className="text-[11px] text-[var(--mm-fg-muted)]">
              Preview first — nothing is overwritten until you click Apply.
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                disabled={generating}
                className="px-3 py-1.5 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="curator-generate-preview-btn"
                disabled={generating}
                onClick={() => void handleGeneratePreview()}
                className="inline-flex items-center gap-1.5 px-4 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                <Wand2 className="w-3.5 h-3.5" />
                <span>{generating ? 'Curating Preview…' : 'Generate Preview'}</span>
              </button>
            </div>
          </>
        )}
      </div>
    </Dialog>
  );
}
