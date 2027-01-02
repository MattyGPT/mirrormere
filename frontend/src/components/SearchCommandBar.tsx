import { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookmarkPlus,
  Clock,
  EyeOff,
  Filter,
  Folder,
  FolderOpen,
  Loader2,
  MapPin,
  Search,
  Sparkles,
  Star,
  Users,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  foldersApi,
  type FolderMatchReason,
  type FolderSearchHit,
} from '../api/folders';
import type {
  MediaType,
  SearchFacetsResponse,
  SearchMode,
  SearchQueryParams,
  SearchResponse,
  SmartQueryAst,
  SmartRule,
} from '../api/types';
import { formatSearchMode } from '../utils/labels';

export interface ActiveHybridSearch {
  q: string;
  mode: SearchMode;
  year_min: number | null;
  year_max: number | null;
  camera: string | null;
  lens: string | null;
  country: string | null;
  city: string | null;
  min_rating: number | null;
  media_type: MediaType | null;
  quality_sharpness: string | null;
  quality_exposure: string | null;
  tag: string | null;
  person_ids: number[];
  min_aesthetic: number | null;
  exclude_blinks: boolean;
  exclude_clutter: boolean;
  bbox: string | null;
}

export const EMPTY_HYBRID_SEARCH: ActiveHybridSearch = {
  q: '',
  mode: 'hybrid',
  year_min: null,
  year_max: null,
  camera: null,
  lens: null,
  country: null,
  city: null,
  min_rating: null,
  media_type: null,
  quality_sharpness: null,
  quality_exposure: null,
  tag: null,
  person_ids: [],
  min_aesthetic: null,
  exclude_blinks: false,
  exclude_clutter: false,
  bbox: null,
};

export function hasActiveHybridCriteria(s: ActiveHybridSearch): boolean {
  return Boolean(
    s.q.trim() ||
      s.year_min !== null ||
      s.year_max !== null ||
      s.camera ||
      s.lens ||
      s.country ||
      s.city ||
      s.min_rating !== null ||
      s.media_type ||
      s.quality_sharpness ||
      s.quality_exposure ||
      s.tag ||
      s.person_ids.length > 0 ||
      s.min_aesthetic !== null ||
      s.exclude_blinks ||
      s.exclude_clutter ||
      s.bbox,
  );
}

export function buildSmartAstFromSearch(s: ActiveHybridSearch): SmartQueryAst {
  const rules: SmartRule[] = [];
  if (s.q.trim()) rules.push({ field: 'text', op: 'contains', value: s.q.trim() });
  if (s.country) rules.push({ field: 'country', op: 'eq', value: s.country });
  if (s.city) rules.push({ field: 'city', op: 'eq', value: s.city });
  if (s.camera) rules.push({ field: 'camera_model', op: 'eq', value: s.camera });
  if (s.lens) rules.push({ field: 'lens_model', op: 'eq', value: s.lens });
  if (s.year_min !== null) rules.push({ field: 'year', op: 'gte', value: s.year_min });
  if (s.year_max !== null) rules.push({ field: 'year', op: 'lte', value: s.year_max });
  if (s.min_rating !== null) rules.push({ field: 'rating', op: 'gte', value: s.min_rating });
  if (s.media_type) rules.push({ field: 'media_type', op: 'eq', value: s.media_type });
  if (s.quality_sharpness) {
    rules.push({ field: 'quality_sharpness', op: 'eq', value: s.quality_sharpness });
  }
  if (s.quality_exposure) {
    rules.push({ field: 'quality_exposure', op: 'eq', value: s.quality_exposure });
  }
  if (s.tag) rules.push({ field: 'tag', op: 'eq', value: s.tag });
  if (s.min_aesthetic !== null) {
    rules.push({ field: 'aesthetic_score', op: 'gte', value: s.min_aesthetic });
  }
  if (s.exclude_blinks) {
    rules.push({
      field: 'exclude_blinks' as SmartRule['field'],
      op: 'eq',
      value: true,
    });
  }
  if (s.exclude_clutter) {
    rules.push({
      field: 'exclude_clutter' as SmartRule['field'],
      op: 'eq',
      value: true,
    });
  }
  if (s.bbox) {
    rules.push({ field: 'bbox', op: 'eq', value: s.bbox });
  }
  const seenPersonIds = new Set<number>();
  for (const rawPid of s.person_ids) {
    const pid =
      typeof rawPid === 'number'
        ? rawPid
        : Number(String(rawPid).trim());
    if (Number.isInteger(pid) && pid > 0 && !seenPersonIds.has(pid)) {
      seenPersonIds.add(pid);
      rules.push({ field: 'person', op: 'eq', value: pid });
    }
  }
  return { match: 'all', rules };
}

interface SearchCommandBarProps {
  open: boolean;
  initialSearch: ActiveHybridSearch;
  libraryId: number | null;
  onClose: () => void;
  onApplySearch: (next: ActiveHybridSearch, preview?: SearchResponse | null) => void;
  onOpenFolder?: (libraryId: number, folderPath: string) => void;
  onSavedSmartCollection?: () => void;
  onOpenAsk?: (initialPrompt?: string) => void;
}

const QUERY_TOKEN_CHIPS: Array<{
  token: string;
  label: string;
  hint: string;
}> = [
  { token: 'person:', label: 'person:', hint: 'Filter by person' },
  { token: 'camera:', label: 'camera:', hint: 'Filter by camera model' },
  { token: 'lens:', label: 'lens:', hint: 'Filter by lens' },
  { token: 'rating:4+', label: 'rating:4+', hint: '4+ star photos' },
  { token: 'iso:', label: 'iso:', hint: 'Filter by ISO' },
  { token: 'year:', label: 'year:', hint: 'Filter by year' },
];

const COMMON_ISOS = ['100', '400', '800', '1600', '3200', '6400', '12800'];

function folderMatchBadgeStyle(reason: FolderMatchReason): string {
  switch (reason) {
    case 'semantic':
    case 'hybrid':
      return 'border-purple-500/45 bg-purple-500/15 text-purple-300';
    case 'fuzzy':
      return 'border-amber-500/45 bg-amber-500/15 text-amber-300';
    case 'tokens':
      return 'border-sky-500/45 bg-sky-500/15 text-sky-300';
    default:
      return 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300';
  }
}

interface ActiveTokenMatch {
  prefix: 'person' | 'camera' | 'lens' | 'rating' | 'iso' | 'year';
  value: string;
  fullMatch: string;
  startIndex: number;
}

function detectTrailingToken(query: string): ActiveTokenMatch | null {
  const m = /(?:^|\s)(person|camera|lens|rating|iso|year):([^\s]*)$/i.exec(query);
  if (!m) return null;
  const prefix = m[1]!.toLowerCase() as ActiveTokenMatch['prefix'];
  const value = m[2] ?? '';
  const tokenText = `${m[1]}:${value}`;
  const startIndex = query.length - tokenText.length;
  return { prefix, value, fullMatch: tokenText, startIndex };
}

function stripStructuredTokens(
  draft: ActiveHybridSearch,
  facets: SearchFacetsResponse | null,
): ActiveHybridSearch {
  const next: ActiveHybridSearch = {
    ...draft,
    person_ids: Array.from(
      new Set(
        draft.person_ids
          .map((id) => (typeof id === 'number' ? id : Number(String(id).trim())))
          .filter((id) => Number.isInteger(id) && id > 0),
      ),
    ),
  };
  let remaining = draft.q;

  // Parse rating:4+ / rating:5
  remaining = remaining.replace(/(?:^|\s)rating:([1-5])\+?(?=\s|$)/gi, (_, digit: string) => {
    next.min_rating = Number(digit);
    return ' ';
  });

  // Parse year:2024
  remaining = remaining.replace(/(?:^|\s)year:(\d{4})(?=\s|$)/gi, (_, yr: string) => {
    const num = Number(yr);
    next.year_min = num;
    next.year_max = num;
    return ' ';
  });

  // Parse person:<id or exact name>
  remaining = remaining.replace(/(?:^|\s)person:("([^"]+)"|([^\s]+))(?=\s|$)/gi, (full, _g1, quoted: string | undefined, bare: string | undefined) => {
    const raw = (quoted ?? bare ?? '').trim();
    if (!raw) return full;
    if (/^\d+$/.test(raw)) {
      const pid = Number(raw);
      if (pid > 0 && !next.person_ids.includes(pid)) {
        next.person_ids = [...next.person_ids, pid];
      }
      return ' ';
    }
    const matched = facets?.people?.find(
      (p) => p.name.toLowerCase() === raw.toLowerCase(),
    );
    if (matched) {
      if (!next.person_ids.includes(matched.id)) {
        next.person_ids = [...next.person_ids, matched.id];
      }
      return ' ';
    }
    return full;
  });

  // Parse camera:"..." or camera:Model
  remaining = remaining.replace(/(?:^|\s)camera:("([^"]+)"|([^\s]+))(?=\s|$)/gi, (full, _g1, quoted: string | undefined, bare: string | undefined) => {
    const raw = (quoted ?? bare ?? '').trim();
    if (!raw) return full;
    const matched =
      facets?.cameras?.find((c) => c.toLowerCase() === raw.toLowerCase()) ?? raw;
    next.camera = matched;
    return ' ';
  });

  // Parse lens:"..." or lens:Model
  remaining = remaining.replace(/(?:^|\s)lens:("([^"]+)"|([^\s]+))(?=\s|$)/gi, (full, _g1, quoted: string | undefined, bare: string | undefined) => {
    const raw = (quoted ?? bare ?? '').trim();
    if (!raw) return full;
    const matched =
      facets?.lenses?.find((l) => l.toLowerCase() === raw.toLowerCase()) ?? raw;
    next.lens = matched;
    return ' ';
  });

  next.q = remaining.replace(/\s+/g, ' ').trim();
  return next;
}

const MODES: Array<{ id: SearchMode; label: string; title: string }> = [
  { id: 'hybrid', label: 'Smart', title: 'Combines exact words, tags, and visual meaning' },
  { id: 'keyword', label: 'Keywords', title: 'Matches filenames, captions, places, and tags' },
  { id: 'semantic', label: 'Meaning', title: 'Finds photos by mood, scene, or visual description' },
];

export function SearchCommandBar({
  open,
  initialSearch,
  libraryId,
  onClose,
  onApplySearch,
  onOpenFolder,
  onSavedSmartCollection,
  onOpenAsk,
}: SearchCommandBarProps) {
  const [draft, setDraft] = useState<ActiveHybridSearch>(initialSearch);
  const [facets, setFacets] = useState<SearchFacetsResponse | null>(null);
  const [preview, setPreview] = useState<SearchResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const [matchingFolders, setMatchingFolders] = useState<FolderSearchHit[]>([]);
  const [searchingFolders, setSearchingFolders] = useState(false);
  const [peopleFilter, setPeopleFilter] = useState('');
  const [tagFilter, setTagFilter] = useState('');

  // Save as Smart Collection inline drawer
  const [savingSmart, setSavingSmart] = useState(false);
  const [smartName, setSmartName] = useState('');
  const [smartNotice, setSmartNotice] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setDraft(initialSearch);
    setPeopleFilter('');
    setTagFilter('');
    setMatchingFolders([]);
    setSearchingFolders(false);
    setSavingSmart(false);
    setSmartNotice(null);
    setTimeout(() => inputRef.current?.focus(), 0);

    let cancelled = false;
    apiClient
      .getSearchFacets(libraryId)
      .then((res) => {
        if (!cancelled) setFacets(res);
      })
      .catch(() => {
        if (!cancelled) setFacets(null);
      });

    return () => {
      cancelled = true;
    };
  }, [open, initialSearch, libraryId]);

  // Live debounced folder search alongside photo search
  useEffect(() => {
    if (!open) return;
    const freeQuery = draft.q
      .replace(/(?:^|\s)(?:person|camera|lens|rating|iso|year):(?:"[^"]*"|[^\s]*)/gi, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    if (freeQuery.length < 2) {
      setMatchingFolders([]);
      setSearchingFolders(false);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setSearchingFolders(true);
      void foldersApi
        .searchFolders(freeQuery, {
          libraryId,
          limit: 6,
          signal: controller.signal,
        })
        .then((res) => {
          if (!controller.signal.aborted) {
            setMatchingFolders(res.items ?? []);
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            setMatchingFolders([]);
          }
        })
        .finally(() => {
          if (!controller.signal.aborted) {
            setSearchingFolders(false);
          }
        });
    }, 200);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [open, draft.q, libraryId]);

  const activeToken = useMemo(() => detectTrailingToken(draft.q), [draft.q]);

  const tokenSuggestions = useMemo<Array<{ label: string; meta?: string; apply: () => void }>>(() => {
    if (!activeToken) return [];
    const val = activeToken.value.toLowerCase();
    const stripTrailing = () =>
      draft.q.slice(0, activeToken.startIndex).trimEnd();

    if (activeToken.prefix === 'person') {
      const people = facets?.people ?? [];
      return people
        .filter((p) => !val || p.name.toLowerCase().includes(val) || String(p.id) === val)
        .slice(0, 8)
        .map((p) => ({
          label: p.name,
          meta: `${p.asset_count} photos`,
          apply: () => {
            const numericId = Number(p.id);
            setDraft((prev) => ({
              ...prev,
              q: stripTrailing(),
              person_ids: prev.person_ids.includes(numericId)
                ? prev.person_ids
                : [...prev.person_ids, numericId],
            }));
            inputRef.current?.focus();
          },
        }));
    }

    if (activeToken.prefix === 'camera') {
      return (facets?.cameras ?? [])
        .filter((c) => !val || c.toLowerCase().includes(val))
        .slice(0, 8)
        .map((cam) => ({
          label: cam,
          apply: () => {
            setDraft((prev) => ({
              ...prev,
              q: stripTrailing(),
              camera: cam,
            }));
            inputRef.current?.focus();
          },
        }));
    }

    if (activeToken.prefix === 'lens') {
      return (facets?.lenses ?? [])
        .filter((l) => !val || l.toLowerCase().includes(val))
        .slice(0, 8)
        .map((lens) => ({
          label: lens,
          apply: () => {
            setDraft((prev) => ({
              ...prev,
              q: stripTrailing(),
              lens,
            }));
            inputRef.current?.focus();
          },
        }));
    }

    if (activeToken.prefix === 'year') {
      return (facets?.years ?? [])
        .filter((y) => !val || String(y).includes(val))
        .slice(0, 8)
        .map((yr) => ({
          label: String(yr),
          apply: () => {
            setDraft((prev) => ({
              ...prev,
              q: stripTrailing(),
              year_min: yr,
              year_max: yr,
            }));
            inputRef.current?.focus();
          },
        }));
    }

    if (activeToken.prefix === 'rating') {
      return [5, 4, 3, 2, 1]
        .filter((r) => !val || `${r}+`.startsWith(val))
        .map((r) => ({
          label: `${r}+ stars`,
          apply: () => {
            setDraft((prev) => ({
              ...prev,
              q: stripTrailing(),
              min_rating: r,
            }));
            inputRef.current?.focus();
          },
        }));
    }

    if (activeToken.prefix === 'iso') {
      return COMMON_ISOS.filter((iso) => !val || iso.startsWith(val)).map((iso) => ({
        label: `ISO ${iso}`,
        apply: () => {
          const prefixBase = stripTrailing();
          setDraft((prev) => ({
            ...prev,
            q: prefixBase ? `${prefixBase} iso:${iso} ` : `iso:${iso} `,
          }));
          inputRef.current?.focus();
        },
      }));
    }

    return [];
  }, [activeToken, draft.q, facets]);

  // Live debounced search preview inside command bar
  useEffect(() => {
    if (!open) return;
    if (!hasActiveHybridCriteria(draft)) {
      setPreview(null);
      return;
    }

    let cancelled = false;
    const timer = setTimeout(() => {
      setSearching(true);
      const params: SearchQueryParams = {
        q: draft.q.trim() || undefined,
        mode: draft.mode,
        year_min: draft.year_min,
        year_max: draft.year_max,
        camera: draft.camera,
        lens: draft.lens,
        country: draft.country,
        city: draft.city,
        min_rating: draft.min_rating,
        media_type: draft.media_type,
        quality_sharpness: draft.quality_sharpness,
        quality_exposure: draft.quality_exposure,
        tag: draft.tag,
        library_id: libraryId,
        person_ids: draft.person_ids.length > 0 ? draft.person_ids : undefined,
        min_aesthetic: draft.min_aesthetic,
        exclude_blinks: draft.exclude_blinks || undefined,
        exclude_clutter: draft.exclude_clutter || undefined,
        bbox: draft.bbox,
        limit: 120,
      };
      apiClient
        .search(params)
        .then((res) => {
          if (!cancelled) setPreview(res);
        })
        .catch(() => {
          if (!cancelled) setPreview(null);
        })
        .finally(() => {
          if (!cancelled) setSearching(false);
        });
    }, 150);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [open, draft, libraryId]);

  if (!open) return null;

  const handleApply = (e?: React.FormEvent) => {
    e?.preventDefault();
    const resolved = stripStructuredTokens(draft, facets);
    onApplySearch(resolved, preview);
    onClose();
  };

  const handleSaveSmartCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = smartName.trim();
    if (!name) return;
    const resolved = stripStructuredTokens(draft, facets);
    const ast = buildSmartAstFromSearch(resolved);
    await apiClient.createCollection({
      name,
      kind: 'smart',
      smart_query_json: ast,
    });
    setSmartName('');
    setSavingSmart(false);
    setSmartNotice(`Saved smart collection "${name}"`);
    onSavedSmartCollection?.();
  };

  const handleTokenChipClick = (token: string) => {
    if (token === 'rating:4+') {
      setDraft((prev) => ({
        ...prev,
        min_rating: prev.min_rating === 4 ? null : 4,
      }));
      inputRef.current?.focus();
      return;
    }
    setDraft((prev) => {
      const base = prev.q.trimEnd();
      const nextQ = base ? `${base} ${token}` : token;
      return { ...prev, q: nextQ };
    });
    inputRef.current?.focus();
  };

  const handleJumpToFolder = (hit: FolderSearchHit) => {
    onOpenFolder?.(hit.library_id, hit.folder_path);
    onClose();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center pt-[8vh] bg-black/70 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Search and Filter Photos"
      data-testid="search-command-bar"
      onClick={onClose}
    >
      <div
        className="w-full max-w-3xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Top Query Bar */}
        <form
          onSubmit={handleApply}
          className="flex items-center gap-2 px-3.5 py-2.5 border-b border-[var(--mm-border)]"
        >
          <Search className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={draft.q}
            onChange={(e) => setDraft({ ...draft, q: e.target.value })}
            placeholder='Describe what you want… e.g. "moody rainy neon street in Tokyo 2024"'
            aria-label="Search photos query"
            className="flex-1 bg-transparent text-sm text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] focus:outline-none"
          />

          {/* Mode Toggle */}
          <div
            className="flex items-center p-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius shrink-0"
            role="group"
            aria-label="Search mode"
          >
            {MODES.map((m) => (
              <button
                key={m.id}
                type="button"
                title={m.title}
                onClick={() => setDraft({ ...draft, mode: m.id })}
                aria-pressed={draft.mode === m.id}
                className={`px-2 py-0.5 text-[11px] font-medium rounded transition-colors ${
                  draft.mode === m.id
                    ? 'bg-[var(--mm-accent)] text-[#11121a]'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {m.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close search bar"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-4 h-4" />
          </button>
        </form>

        {/* Structured Query-Token Autocomplete Chips */}
        <div
          data-testid="search-token-chips"
          className="px-3.5 py-1.5 border-b border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/45 flex flex-wrap items-center gap-1.5 text-[11px]"
        >
          <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] mr-0.5">
            Tokens:
          </span>
          {QUERY_TOKEN_CHIPS.map((chip) => {
            const isRatingActive = chip.token === 'rating:4+' && draft.min_rating === 4;
            return (
              <button
                key={chip.token}
                type="button"
                title={chip.hint}
                data-testid={`search-token-chip-${chip.token.replace(/[^a-z0-9]/gi, '-')}`}
                onClick={() => handleTokenChipClick(chip.token)}
                className={`px-1.5 py-0.5 font-mono-tabular text-[11px] border mm-radius transition-colors ${
                  isRatingActive
                    ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)] font-medium'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                }`}
              >
                {chip.label}
              </button>
            );
          })}
        </div>

        {/* Inline Autocomplete Dropdown for Active Structured Token */}
        {activeToken && tokenSuggestions.length > 0 && (
          <div
            data-testid="search-token-autocomplete"
            className="px-3.5 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/80 space-y-1"
          >
            <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Suggestions for <code className="text-[var(--mm-accent)]">{activeToken.prefix}:</code>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {tokenSuggestions.map((sug) => (
                <button
                  key={sug.label}
                  type="button"
                  onClick={sug.apply}
                  className="inline-flex items-center gap-1.5 px-2 py-1 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] transition-colors mm-radius"
                >
                  <span>{sug.label}</span>
                  {sug.meta && (
                    <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                      {sug.meta}
                    </span>
                  )}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Instant Matching Folders Section (Multi-token + Semantic) */}
        {(searchingFolders || matchingFolders.length > 0) && (
          <div
            data-testid="search-matching-folders"
            className="px-3.5 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/60 space-y-1.5"
          >
            <div className="flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              <span className="inline-flex items-center gap-1.5">
                <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Matching Folders ({matchingFolders.length})</span>
              </span>
              {searchingFolders && (
                <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />
              )}
            </div>
            {matchingFolders.length > 0 && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                {matchingFolders.map((hit) => {
                  const coverSrc =
                    hit.cover_url ||
                    (hit.cover_asset_id !== null
                      ? foldersApi.folderCoverUrl(hit.cover_asset_id)
                      : null);
                  return (
                    <button
                      key={`${hit.library_id}:${hit.folder_path}`}
                      type="button"
                      data-testid={`search-folder-hit-${hit.library_id}-${hit.folder_path}`}
                      onClick={() => handleJumpToFolder(hit)}
                      className="flex items-center justify-between gap-2 px-2 py-1.5 text-left border border-[var(--mm-border)]/80 bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] transition-colors mm-radius"
                    >
                      <div className="flex items-center gap-2 min-w-0 flex-1">
                        {coverSrc ? (
                          <img
                            src={coverSrc}
                            alt=""
                            className="w-7 h-7 rounded object-cover shrink-0 border border-[var(--mm-border)]/60"
                          />
                        ) : (
                          <div className="w-7 h-7 rounded bg-[var(--mm-bg)] border border-[var(--mm-border)]/60 flex items-center justify-center shrink-0">
                            <Folder className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          </div>
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                            {hit.leaf_name || hit.library_name}
                          </div>
                          <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] truncate">
                            {hit.folder_path || `${hit.library_name} (Root)`}
                          </div>
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <span
                          className={`px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide border mm-radius ${folderMatchBadgeStyle(hit.match_reason)}`}
                        >
                          {hit.match_reason}
                        </span>
                        <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          {hit.asset_count}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* Facets Grid */}
        <div className="p-4 space-y-3.5 text-xs max-h-[65vh] overflow-y-auto">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              <Filter className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
              <span>Filters</span>
            </div>
            {hasActiveHybridCriteria(draft) && (
              <button
                type="button"
                onClick={() => setDraft(EMPTY_HYBRID_SEARCH)}
                className="text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                Reset all
              </button>
            )}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
            {/* Country */}
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Country</span>
              <select
                aria-label="Facet Country"
                value={draft.country ?? ''}
                onChange={(e) => setDraft({ ...draft, country: e.target.value || null })}
                className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="">Any Country</option>
                {(facets?.countries ?? []).map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>

            {/* City */}
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">City</span>
              <select
                aria-label="Facet City"
                value={draft.city ?? ''}
                onChange={(e) => setDraft({ ...draft, city: e.target.value || null })}
                className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="">Any City</option>
                {(facets?.cities ?? []).map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>

            {/* Camera */}
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Camera</span>
              <select
                aria-label="Facet Camera"
                value={draft.camera ?? ''}
                onChange={(e) => setDraft({ ...draft, camera: e.target.value || null })}
                className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="">Any Camera</option>
                {(facets?.cameras ?? []).map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>

            {/* Lens */}
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Lens</span>
              <select
                aria-label="Facet Lens"
                value={draft.lens ?? ''}
                onChange={(e) => setDraft({ ...draft, lens: e.target.value || null })}
                className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="">Any Lens</option>
                {(facets?.lenses ?? []).map((l) => (
                  <option key={l} value={l}>
                    {l}
                  </option>
                ))}
              </select>
            </label>

            {/* Year Range */}
            <div className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Year Range</span>
              <div className="flex items-center gap-1">
                <input
                  type="number"
                  aria-label="Year Min"
                  placeholder="From"
                  value={draft.year_min ?? ''}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      year_min: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                  className="w-1/2 h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
                <input
                  type="number"
                  aria-label="Year Max"
                  placeholder="To"
                  value={draft.year_max ?? ''}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      year_max: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                  className="w-1/2 h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
              </div>
            </div>

            {/* Media Type */}
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Media Type</span>
              <select
                aria-label="Facet Media Type"
                value={draft.media_type ?? ''}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    media_type: (e.target.value || null) as MediaType | null,
                  })
                }
                className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="">All Media</option>
                <option value="photo">Photos</option>
                <option value="video">Videos</option>
                <option value="animated">Animated</option>
              </select>
            </label>
          </div>

          {/* Quick Rating + Quality Chips */}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <div className="flex items-center gap-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] mr-1">Rating:</span>
              {[1, 2, 3, 4, 5].map((r) => {
                const active = draft.min_rating === r;
                return (
                  <button
                    key={r}
                    type="button"
                    onClick={() => setDraft({ ...draft, min_rating: active ? null : r })}
                    className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 font-mono-tabular text-[11px] border mm-radius ${
                      active
                        ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)]'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                    }`}
                  >
                    <span>{r}+</span>
                    <Star className="w-2.5 h-2.5 fill-current" />
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] mr-1">Quality:</span>
              <button
                type="button"
                onClick={() =>
                  setDraft({
                    ...draft,
                    quality_sharpness: draft.quality_sharpness === 'sharp' ? null : 'sharp',
                  })
                }
                className={`px-2 py-0.5 text-[11px] border mm-radius ${
                  draft.quality_sharpness === 'sharp'
                    ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                }`}
              >
                Sharp
              </button>
              <button
                type="button"
                onClick={() =>
                  setDraft({
                    ...draft,
                    quality_exposure:
                      draft.quality_exposure === 'balanced' ? null : 'balanced',
                  })
                }
                className={`px-2 py-0.5 text-[11px] border mm-radius ${
                  draft.quality_exposure === 'balanced'
                    ? 'border-[var(--mm-success)] bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                }`}
              >
                Well-Exposed
              </button>
            </div>
          </div>

          {/* Sprint 2A: Aesthetic Quality Score, Blink & Clutter Culling Filters + Map Area Pill */}
          <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-[var(--mm-border)]/50">
            <div className="flex items-center gap-1" role="group" aria-label="Quality Score">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] mr-1">
                Quality Score:
              </span>
              {(
                [
                  { value: null, label: 'Any' },
                  { value: 7, label: '7+' },
                  { value: 8, label: '8+' },
                ] as Array<{ value: number | null; label: string }>
              ).map((opt) => {
                const active = draft.min_aesthetic === opt.value;
                return (
                  <button
                    key={opt.label}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setDraft({ ...draft, min_aesthetic: opt.value })}
                    className={`px-2 py-0.5 font-mono-tabular text-[11px] border mm-radius transition-colors ${
                      active
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              aria-pressed={draft.exclude_blinks}
              onClick={() => setDraft({ ...draft, exclude_blinks: !draft.exclude_blinks })}
              className={`inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border mm-radius transition-colors ${
                draft.exclude_blinks
                  ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/18 text-[var(--mm-warning)] font-medium'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <EyeOff className="w-3 h-3" />
              <span>Hide Blinking Shots</span>
            </button>

            <button
              type="button"
              aria-pressed={draft.exclude_clutter}
              onClick={() => setDraft({ ...draft, exclude_clutter: !draft.exclude_clutter })}
              className={`inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border mm-radius transition-colors ${
                draft.exclude_clutter
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-medium'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Sparkles className="w-3 h-3" />
              <span>Hide Clutter &amp; Screenshots</span>
            </button>

            {draft.bbox && (
              <span
                data-testid="search-map-area-pill"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] mm-radius"
              >
                <MapPin className="w-3 h-3" />
                <span>Map Area</span>
                <button
                  type="button"
                  aria-label="Clear Map Area filter"
                  onClick={() => setDraft({ ...draft, bbox: null })}
                  className="ml-0.5 hover:text-[var(--mm-fg)]"
                >
                  <X className="w-3 h-3" />
                </button>
              </span>
            )}
          </div>

          {/* People Multi-Select Chips (AND filter) with Inline Search */}
          {facets?.people && facets.people.length > 0 && (() => {
            const q = peopleFilter.trim().toLowerCase();
            const matchingPeople = q
              ? facets.people.filter((p) => p.name.toLowerCase().includes(q))
              : facets.people;
            const visiblePeople = q
              ? matchingPeople
              : (() => {
                  const top = matchingPeople.slice(0, 24);
                  const topIds = new Set(top.map((p) => p.id));
                  const extraSelected = matchingPeople.filter(
                    (p) => draft.person_ids.includes(p.id) && !topIds.has(p.id),
                  );
                  return [...extraSelected, ...top];
                })();

            return (
              <div className="space-y-1.5 pt-1" data-testid="search-people-facets">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1 text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    <Users className="w-3 h-3 text-[var(--mm-accent)]" />
                    <span>People ({facets.people.length})</span>
                  </span>
                  <div className="relative flex items-center w-44">
                    <Search className="w-3 h-3 text-[var(--mm-fg-muted)] absolute left-2 pointer-events-none" />
                    <input
                      type="text"
                      value={peopleFilter}
                      onChange={(e) => setPeopleFilter(e.target.value)}
                      placeholder="Filter people…"
                      aria-label="Filter people facet"
                      data-testid="search-people-filter"
                      className="w-full h-6 pl-6 pr-5 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
                    />
                    {peopleFilter && (
                      <button
                        type="button"
                        onClick={() => setPeopleFilter('')}
                        aria-label="Clear people filter"
                        className="absolute right-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        <X className="w-2.5 h-2.5" />
                      </button>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 max-h-28 overflow-y-auto">
                  {visiblePeople.length === 0 ? (
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">
                      No people match &ldquo;{peopleFilter.trim()}&rdquo;
                    </span>
                  ) : (
                    visiblePeople.map((person) => {
                      const personId = Number(person.id);
                      const selected = draft.person_ids.includes(personId);
                      return (
                        <button
                          key={personId}
                          type="button"
                          aria-pressed={selected}
                          onClick={() =>
                            setDraft({
                              ...draft,
                              person_ids: selected
                                ? draft.person_ids.filter((id) => Number(id) !== personId)
                                : [...draft.person_ids, personId],
                            })
                          }
                          className={`px-2 py-0.5 text-[11px] border mm-radius transition-colors ${
                            selected
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                          }`}
                        >
                          {person.name}
                          <span className="ml-1 font-mono-tabular text-[10px] opacity-70">
                            {person.asset_count}
                          </span>
                        </button>
                      );
                    })
                  )}
                </div>
                {!q && facets.people.length > visiblePeople.length && (
                  <div className="text-[10px] text-[var(--mm-fg-muted)]">
                    Showing top {visiblePeople.length} of {facets.people.length} people — type to search all
                  </div>
                )}
              </div>
            );
          })()}

          {/* Tag Chips with Inline Search (no hard 14-tag cap) */}
          {facets && facets.tags.length > 0 && (() => {
            const q = tagFilter.trim().toLowerCase();
            const matchingTags = q
              ? facets.tags.filter((t) => t.toLowerCase().includes(q))
              : facets.tags;
            const visibleTags = q
              ? matchingTags
              : (() => {
                  const top = matchingTags.slice(0, 24);
                  if (draft.tag && !top.includes(draft.tag) && matchingTags.includes(draft.tag)) {
                    return [draft.tag, ...top];
                  }
                  return top;
                })();

            return (
              <div className="space-y-1.5 pt-1" data-testid="search-tags-facets">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    Tags ({facets.tags.length})
                  </span>
                  <div className="relative flex items-center w-44">
                    <Search className="w-3 h-3 text-[var(--mm-fg-muted)] absolute left-2 pointer-events-none" />
                    <input
                      type="text"
                      value={tagFilter}
                      onChange={(e) => setTagFilter(e.target.value)}
                      placeholder="Filter tags…"
                      aria-label="Filter tags facet"
                      data-testid="search-tags-filter"
                      className="w-full h-6 pl-6 pr-5 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
                    />
                    {tagFilter && (
                      <button
                        type="button"
                        onClick={() => setTagFilter('')}
                        aria-label="Clear tags filter"
                        className="absolute right-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        <X className="w-2.5 h-2.5" />
                      </button>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1 max-h-28 overflow-y-auto">
                  {visibleTags.length === 0 ? (
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">
                      No tags match &ldquo;{tagFilter.trim()}&rdquo;
                    </span>
                  ) : (
                    visibleTags.map((t) => {
                      const active = draft.tag === t;
                      return (
                        <button
                          key={t}
                          type="button"
                          onClick={() => setDraft({ ...draft, tag: active ? null : t })}
                          className={`px-1.5 py-0.5 text-[10px] border rounded transition-colors ${
                            active
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                          }`}
                        >
                          #{t}
                        </button>
                      );
                    })
                  )}
                </div>
                {!q && facets.tags.length > visibleTags.length && (
                  <div className="text-[10px] text-[var(--mm-fg-muted)]">
                    Showing top {visibleTags.length} of {facets.tags.length} tags — type to search all
                  </div>
                )}
              </div>
            );
          })()}

          {/* Save as Smart Collection Inline Form */}
          {savingSmart && (
            <form
              onSubmit={(e) => void handleSaveSmartCollection(e)}
              className="flex items-center gap-2 p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)] mm-radius"
            >
              <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
              <input
                type="text"
                value={smartName}
                onChange={(e) => setSmartName(e.target.value)}
                placeholder="Smart collection name…"
                aria-label="Smart collection name"
                className="flex-1 bg-transparent text-xs focus:outline-none"
              />
              <button
                type="submit"
                disabled={!smartName.trim()}
                className="px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius disabled:opacity-40"
              >
                Save Smart Collection
              </button>
              <button
                type="button"
                onClick={() => setSavingSmart(false)}
                className="px-2 py-1 text-[11px] text-[var(--mm-fg-muted)]"
              >
                Cancel
              </button>
            </form>
          )}

          {smartNotice && (
            <div className="text-[11px] text-[var(--mm-success)]">{smartNotice}</div>
          )}
        </div>

        {/* Footer: Live Result Count + Latency Pill + Actions */}
        <div className="px-4 py-2.5 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
            {searching ? (
              <span>Searching…</span>
            ) : preview ? (
              <>
                <span data-testid="search-result-count" className="text-[var(--mm-fg)] font-semibold">
                  {preview.total_count.toLocaleString()} results
                </span>
                <span
                  data-testid="search-latency-pill"
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[10px]"
                >
                  <Clock className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                  {preview.query_ms.toFixed(1)} ms · {formatSearchMode(preview.mode)}
                </span>
              </>
            ) : (
              <span>Type a description or pick filters to search your library</span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {onOpenAsk && (
              <button
                type="button"
                onClick={() => {
                  const query = draft.q.trim();
                  onClose();
                  onOpenAsk(query || undefined);
                }}
                title="Open Ask Mirrormere conversational assistant (a)"
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-accent)]/50 hover:border-[var(--mm-accent)] bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] mm-radius"
              >
                <Sparkles className="w-3.5 h-3.5" />
                <span>Ask</span>
              </button>
            )}
            {hasActiveHybridCriteria(draft) && (
              <button
                type="button"
                onClick={() => setSavingSmart((s) => !s)}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
              >
                <BookmarkPlus className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Save as Smart Collection</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => handleApply()}
              className="px-3.5 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
            >
              Show Results
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
