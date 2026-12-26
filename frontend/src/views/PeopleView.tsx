import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Check,
  CheckCheck,
  ChevronDown,
  Eye,
  EyeOff,
  GitMerge,
  Image as ImageIcon,
  PawPrint,
  Pencil,
  Pin,
  RefreshCw,
  RotateCcw,
  Scissors,
  Search,
  Sparkles,
  Star,
  Undo2,
  UserCheck,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import type {
  AssetSummary,
  EntityType,
  EntityTypeFilter,
  FaceClusterOut,
  FaceDetectionOut,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonSummaryOut,
} from '../api/types';
import { FaceContextModal } from '../components/FaceContextModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import { formatUndoAction } from '../utils/labels';

const UNNAMED_GROUPS_PAGE_SIZE = 24;
const HIDDEN_GROUPS_PAGE_SIZE = 24;
const PERSON_ASSETS_PAGE_SIZE = 120;
const SUGGESTIONS_INITIAL_VISIBLE = 40;

function getIgnoredClusterCount(ov: PeopleOverviewResponse | null): number {
  if (!ov) return 0;
  return ov.ignored_cluster_count ?? ov.stats.ignored_clusters ?? 0;
}

function withAdjustedHiddenCount(
  prev: PeopleOverviewResponse,
  delta: number,
): PeopleOverviewResponse {
  const nextCount = Math.max(0, getIgnoredClusterCount(prev) + delta);
  return {
    ...prev,
    ignored_cluster_count: nextCount,
    stats: {
      ...prev.stats,
      ignored_clusters: nextCount,
    },
  };
}

function sortPeopleList(list: PersonSummaryOut[]): PersonSummaryOut[] {
  return [...list].sort((a, b) => {
    const favDiff = Number(Boolean(b.is_favorite)) - Number(Boolean(a.is_favorite));
    if (favDiff !== 0) return favDiff;
    const faceDiff = b.face_count - a.face_count;
    if (faceDiff !== 0) return faceDiff;
    const nameDiff = a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    if (nameDiff !== 0) return nameDiff;
    return a.id - b.id;
  });
}

function upsertPersonForFilter(
  people: PersonSummaryOut[],
  person: PersonSummaryOut,
  filter: EntityTypeFilter,
): PersonSummaryOut[] {
  const personType: EntityType = person.entity_type ?? 'person';
  const filtered = people.filter((p) => p.id !== person.id);
  if (filter !== 'all' && personType !== filter) {
    return filtered;
  }
  return sortPeopleList([...filtered, person]);
}

function sortClustersList(list: FaceClusterOut[]): FaceClusterOut[] {
  return [...list].sort((a, b) => {
    const faceDiff = b.face_count - a.face_count;
    if (faceDiff !== 0) return faceDiff;
    return a.id - b.id;
  });
}

function upsertCluster(clusters: FaceClusterOut[], cluster: FaceClusterOut): FaceClusterOut[] {
  const without = clusters.filter((c) => c.id !== cluster.id);
  return sortClustersList([...without, cluster]);
}

function getClusterSampleFaceIds(cluster: FaceClusterOut): number[] {
  const ids: number[] = [];
  const seen = new Set<number>();
  for (const face of cluster.sample_faces) {
    if (face.id > 0 && !seen.has(face.id)) {
      seen.add(face.id);
      ids.push(face.id);
    }
  }
  if (
    cluster.representative_face_id &&
    cluster.representative_face_id > 0 &&
    !seen.has(cluster.representative_face_id)
  ) {
    ids.push(cluster.representative_face_id);
  }
  return ids;
}

function formatPeopleError(
  err: unknown,
  fallbackPrefix: string,
  options: { clusterAction?: boolean } = {},
): { text: string; isStaleCluster: boolean } {
  const rawMessage =
    err instanceof ApiError
      ? err.message
      : err instanceof Error
        ? err.message
        : String(err ?? '');
  const cleanMsg = rawMessage
    .replace(/^(?:ApiError|Error):\s*/i, '')
    .trim();

  const looksLikeStaleCluster =
    (Boolean(options.clusterAction) &&
      err instanceof ApiError &&
      (err.status === 404 || err.status === 409)) ||
    /face cluster \d+ not found|no longer available|already updated|already named|already hidden/i.test(
      cleanMsg,
    );

  if (looksLikeStaleCluster) {
    const isInternalJargon =
      /face cluster \d+ not found/i.test(cleanMsg) ||
      /^HTTP \d+$/i.test(cleanMsg) ||
      cleanMsg.length === 0;
    if (isInternalJargon) {
      return {
        text: 'This face group changed while background face indexing was running. The list has been refreshed — please try again.',
        isStaleCluster: true,
      };
    }
    const withRefreshNote = /refresh/i.test(cleanMsg)
      ? cleanMsg
      : `${cleanMsg.replace(/\.$/, '')}. The list has been refreshed.`;
    return {
      text: withRefreshNote,
      isStaleCluster: true,
    };
  }

  return {
    text: cleanMsg ? `${fallbackPrefix}: ${cleanMsg}` : fallbackPrefix,
    isStaleCluster: false,
  };
}

function buildClusterMigrationMap(
  prevClusters: FaceClusterOut[],
  nextClusters: FaceClusterOut[],
): Map<number, number> {
  const nextIdSet = new Set(nextClusters.map((c) => c.id));
  const faceToNextCluster = new Map<number, number>();
  for (const nc of nextClusters) {
    for (const fid of getClusterSampleFaceIds(nc)) {
      if (!faceToNextCluster.has(fid)) {
        faceToNextCluster.set(fid, nc.id);
      }
    }
  }
  const migration = new Map<number, number>();
  for (const prev of prevClusters) {
    if (nextIdSet.has(prev.id)) continue;
    for (const fid of getClusterSampleFaceIds(prev)) {
      const targetId = faceToNextCluster.get(fid);
      if (targetId !== undefined) {
        migration.set(prev.id, targetId);
        break;
      }
    }
  }
  return migration;
}

function migrateDraftMap<T>(
  prev: Record<number, T>,
  migration: Map<number, number>,
): Record<number, T> {
  if (migration.size === 0) return prev;
  let changed = false;
  const next = { ...prev };
  for (const [oldId, newId] of migration.entries()) {
    if (oldId in prev && !(newId in next)) {
      next[newId] = prev[oldId]!;
      delete next[oldId];
      changed = true;
    }
  }
  return changed ? next : prev;
}

interface SearchablePersonPickerProps {
  people: PersonSummaryOut[];
  value: string;
  ariaLabel: string;
  placeholder?: string;
  disabled?: boolean;
  onChange: (personId: string) => void;
  onSubmitSelected?: (personId: number) => void;
}

function SearchablePersonPicker({
  people,
  value,
  ariaLabel,
  placeholder = 'Existing person…',
  disabled = false,
  onChange,
  onSubmitSelected,
}: SearchablePersonPickerProps) {
  const eligiblePeople = people.filter((p) => p.id > 0);
  const selectedPerson = value
    ? eligiblePeople.find((p) => String(p.id) === value) ?? null
    : null;
  const [query, setQuery] = useState(selectedPerson?.name ?? '');
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const prevValueRef = useRef(value);

  useEffect(() => {
    if (value !== prevValueRef.current) {
      prevValueRef.current = value;
      if (!value) {
        setQuery('');
      } else {
        const found = people.find((p) => String(p.id) === value);
        if (found) {
          setQuery(found.name);
        }
      }
    }
  }, [value, people]);

  const trimmed = query.trim().toLowerCase();
  const matches = trimmed
    ? eligiblePeople.filter((p) => p.name.toLowerCase().includes(trimmed))
    : eligiblePeople;

  const selectPerson = (person: PersonSummaryOut) => {
    prevValueRef.current = String(person.id);
    setQuery(person.name);
    onChange(String(person.id));
    setOpen(false);
    setActiveIndex(0);
  };

  const handleInputChange = (nextVal: string) => {
    setQuery(nextVal);
    setOpen(true);
    setActiveIndex(0);
    const clean = nextVal.trim();
    if (!clean) {
      prevValueRef.current = '';
      onChange('');
      return;
    }
    const lower = clean.toLowerCase();
    const exactMatch =
      eligiblePeople.find((p) => p.name.toLowerCase() === lower) ??
      eligiblePeople.find((p) => String(p.id) === clean);
    if (exactMatch) {
      prevValueRef.current = String(exactMatch.id);
      onChange(String(exactMatch.id));
    } else {
      prevValueRef.current = '';
      onChange('');
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        setActiveIndex(0);
      } else if (matches.length > 0) {
        setActiveIndex((idx) => (idx + 1) % matches.length);
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        setActiveIndex(Math.max(0, matches.length - 1));
      } else if (matches.length > 0) {
        setActiveIndex((idx) => (idx - 1 + matches.length) % matches.length);
      }
    } else if (e.key === 'Enter') {
      if (open && matches.length > 0) {
        e.preventDefault();
        const chosen = matches[Math.min(activeIndex, matches.length - 1)]!;
        selectPerson(chosen);
      } else if (value && onSubmitSelected) {
        e.preventDefault();
        const parsed = Number(value);
        if (Number.isFinite(parsed) && parsed > 0) {
          onSubmitSelected(parsed);
        }
      }
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();
      setOpen(false);
    }
  };

  return (
    <div className="relative">
      <div className="relative flex items-center">
        <input
          type="text"
          role="combobox"
          aria-label={ariaLabel}
          aria-expanded={open}
          aria-autocomplete="list"
          disabled={disabled}
          value={query}
          placeholder={placeholder}
          onFocus={() => {
            setOpen(true);
            setActiveIndex(0);
          }}
          onBlur={() => setOpen(false)}
          onChange={(e) => handleInputChange(e.target.value)}
          onKeyDown={handleKeyDown}
          className="h-7 w-40 sm:w-44 pl-2 pr-6 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius disabled:opacity-50"
        />
        <ChevronDown className="pointer-events-none absolute right-1.5 w-3 h-3 text-[var(--mm-fg-muted)]" />
      </div>

      {open && (
        <div
          role="listbox"
          aria-label={`${ariaLabel} options`}
          className="absolute right-0 sm:left-0 top-full mt-1 z-30 w-56 max-h-52 overflow-y-auto border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-lg mm-radius py-1"
        >
          {matches.length === 0 ? (
            <div className="px-2.5 py-1.5 text-[11px] text-[var(--mm-fg-muted)]">
              No matching people
            </div>
          ) : (
            matches.slice(0, 60).map((person, idx) => {
              const isSelected = String(person.id) === value;
              const isHighlighted = idx === activeIndex;
              return (
                <button
                  key={person.id}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    selectPerson(person);
                  }}
                  className={`w-full px-2.5 py-1.5 text-left text-xs flex items-center justify-between gap-2 transition-colors ${
                    isHighlighted
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-fg)]'
                      : isSelected
                        ? 'bg-[var(--mm-accent)]/10 text-[var(--mm-accent)]'
                        : 'text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]'
                  }`}
                >
                  <span className="flex items-center gap-1.5 min-w-0">
                    {person.cover_crop_url ? (
                      <img
                        src={person.cover_crop_url}
                        alt=""
                        loading="lazy"
                        decoding="async"
                        className="w-4 h-4 rounded-full object-cover shrink-0 border border-[var(--mm-border)]"
                      />
                    ) : (
                      <Users className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                    )}
                    <span className="truncate">{person.name}</span>
                    {person.is_favorite && (
                      <Star className="w-3 h-3 fill-[var(--mm-warning)] text-[var(--mm-warning)] shrink-0" />
                    )}
                  </span>
                  <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                    {person.asset_count}
                  </span>
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}

interface ToastMessage {
  text: string;
  tone: 'success' | 'error';
}

export interface PeopleViewProps {
  initialPersonId?: number | null;
  undoSignal?: number;
  refreshSignal?: number;
  onClearInitialPerson?: () => void;
  onConsumedInitialPerson?: () => void;
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  onPeopleChanged?: (people: PersonSummaryOut[]) => void;
}

export function PeopleView({
  initialPersonId = null,
  undoSignal = 0,
  refreshSignal = 0,
  onClearInitialPerson,
  onConsumedInitialPerson,
  onOpenLoupeWithAssets,
  onPeopleChanged,
}: PeopleViewProps) {
  const [overview, setOverview] = useState<PeopleOverviewResponse | null>(null);
  const [entityFilter, setEntityFilter] = useState<EntityTypeFilter>('all');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const [savingPersonIds, setSavingPersonIds] = useState<number[]>([]);
  const [pendingClusterIds, setPendingClusterIds] = useState<number[]>([]);
  const pendingClusterIdsRef = useRef<Set<number>>(new Set());
  const optimisticIdSeqRef = useRef(0);

  // Merge multi-select state
  const [selectedPersonIds, setSelectedPersonIds] = useState<number[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState<number | null>(null);

  // Live filter search for Named People & Pets
  const [peopleSearchQuery, setPeopleSearchQuery] = useState('');

  // Batch multi-select state for Unnamed Face Groups
  const [selectedClusterIds, setSelectedClusterIds] = useState<number[]>([]);
  const lastSelectedClusterIdRef = useRef<number | null>(null);

  // Cluster naming drafts keyed by cluster.id
  const [clusterNameDrafts, setClusterNameDrafts] = useState<Record<number, string>>({});
  const [clusterEntityDrafts, setClusterEntityDrafts] = useState<Record<number, EntityType>>({});
  const [clusterAssignDrafts, setClusterAssignDrafts] = useState<Record<number, string>>({});

  // Person Detail sub-view
  const [selectedPersonId, setSelectedPersonId] = useState<number | null>(initialPersonId);
  const [personDetail, setPersonDetail] = useState<PersonDetailOut | null>(null);
  const [personAssets, setPersonAssets] = useState<AssetSummary[]>([]);
  const [personAssetsNextCursor, setPersonAssetsNextCursor] = useState<string | null>(null);
  const [personAssetsTotalCount, setPersonAssetsTotalCount] = useState(0);
  const [loadingMorePersonAssets, setLoadingMorePersonAssets] = useState(false);
  const loadingMorePersonAssetsRef = useRef(false);
  const personDetailScrollRef = useRef<HTMLDivElement | null>(null);
  const personAssetsSentinelRef = useRef<HTMLDivElement | null>(null);
  const [detailTab, setDetailTab] = useState<'photos' | 'faces'>('photos');
  const [loadingDetail, setLoadingDetail] = useState(false);

  // Inline rename state
  const [editingName, setEditingName] = useState(false);
  const [renameDraft, setRenameDraft] = useState('');

  // Split faces state
  const [selectedFaceIds, setSelectedFaceIds] = useState<number[]>([]);
  const [splitNameDraft, setSplitNameDraft] = useState('');
  const [splitAddNegative, setSplitAddNegative] = useState(true);
  const lastSelectedFaceIdRef = useRef<number | null>(null);

  // Review Suggestions batch selection & grid expansion state
  const [selectedSuggestionIds, setSelectedSuggestionIds] = useState<number[]>([]);
  const [showAllSuggestions, setShowAllSuggestions] = useState(false);
  const lastSelectedSuggestionIdRef = useRef<number | null>(null);

  // Global "Approve All Suggestions" inline confirmation state
  const [confirmApproveAllSuggestions, setConfirmApproveAllSuggestions] = useState(false);

  // Progressive pagination for Unnamed Face Groups (prevents mounting thousands of face <img>s at once)
  const [visibleClusterCount, setVisibleClusterCount] = useState(UNNAMED_GROUPS_PAGE_SIZE);
  const overviewScrollRef = useRef<HTMLDivElement | null>(null);
  const loadMoreSentinelRef = useRef<HTMLDivElement | null>(null);

  // Hidden (Ignored) Face Groups panel state
  const [showHiddenGroups, setShowHiddenGroups] = useState(false);
  const [hiddenClusters, setHiddenClusters] = useState<FaceClusterOut[]>([]);
  const [hiddenTotalCount, setHiddenTotalCount] = useState(0);
  const [loadingHidden, setLoadingHidden] = useState(false);
  const [loadingMoreHidden, setLoadingMoreHidden] = useState(false);

  // Face Photo Context Lightbox state
  const [contextModal, setContextModal] = useState<{
    faces: FaceDetectionOut[];
    initialIndex: number;
    groupLabel: string;
  } | null>(null);

  const openFaceContext = useCallback(
    (faces: FaceDetectionOut[], initialIndex: number, groupLabel: string) => {
      if (faces.length === 0) return;
      setContextModal({ faces, initialIndex, groupLabel });
    },
    [],
  );

  const closeFaceContext = useCallback(() => {
    setContextModal(null);
  }, []);

  const handleOpenContextAssetInLoupe = useCallback(
    (asset: AssetSummary) => {
      setContextModal(null);
      onOpenLoupeWithAssets([asset], 0);
    },
    [onOpenLoupeWithAssets],
  );

  const lastUndoSignalRef = useRef<number>(undoSignal);
  const lastRefreshSignalRef = useRef<number>(refreshSignal);
  const inFlightMutationsRef = useRef(0);
  const pendingSilentRefreshRef = useRef(false);
  const overviewRef = useRef<PeopleOverviewResponse | null>(null);
  overviewRef.current = overview;
  const showHiddenGroupsRef = useRef(showHiddenGroups);
  showHiddenGroupsRef.current = showHiddenGroups;

  const showToast = useCallback((text: string, tone: 'success' | 'error' = 'success') => {
    setToast({ text, tone });
  }, []);

  const markPersonSaving = useCallback((personId: number, saving: boolean) => {
    setSavingPersonIds((prev) =>
      saving
        ? prev.includes(personId)
          ? prev
          : [...prev, personId]
        : prev.filter((id) => id !== personId),
    );
  }, []);

  const markClusterPending = useCallback((clusterId: number, pending: boolean) => {
    if (pending) {
      pendingClusterIdsRef.current.add(clusterId);
    } else {
      pendingClusterIdsRef.current.delete(clusterId);
    }
    setPendingClusterIds((prev) =>
      pending
        ? prev.includes(clusterId)
          ? prev
          : [...prev, clusterId]
        : prev.filter((id) => id !== clusterId),
    );
  }, []);

  const commitOverviewUpdate = useCallback(
    (updater: (prev: PeopleOverviewResponse) => PeopleOverviewResponse) => {
      const current = overviewRef.current;
      if (!current) return;
      const next = updater(current);
      overviewRef.current = next;
      setOverview(next);
      if (entityFilter === 'all') {
        onPeopleChanged?.(next.people);
      }
    },
    [entityFilter, onPeopleChanged],
  );

  const loadOverview = useCallback(
    async (options: { silent?: boolean } = {}) => {
      const silent = Boolean(options.silent);
      if (!silent) {
        setLoading(true);
      }
      try {
        const res = await apiClient.getPeople(entityFilter);
        const prevClusters = overviewRef.current?.clusters ?? [];
        if (silent && prevClusters.length > 0) {
          const migration = buildClusterMigrationMap(prevClusters, res.clusters ?? []);
          if (migration.size > 0) {
            setClusterNameDrafts((prev) => migrateDraftMap(prev, migration));
            setClusterAssignDrafts((prev) => migrateDraftMap(prev, migration));
            setClusterEntityDrafts((prev) => migrateDraftMap(prev, migration));
          }
        }
        overviewRef.current = res;
        setOverview(res);
        if (entityFilter === 'all') {
          onPeopleChanged?.(res.people ?? []);
        }
      } catch {
        if (!silent) {
          setOverview(null);
        }
      } finally {
        if (!silent) {
          setLoading(false);
        }
      }
    },
    [entityFilter, onPeopleChanged],
  );

  const loadHiddenClusters = useCallback(
    async (options: { silent?: boolean; append?: boolean; offset?: number } = {}) => {
      const silent = Boolean(options.silent);
      const append = Boolean(options.append);
      const offset = options.offset ?? 0;
      if (append) {
        setLoadingMoreHidden(true);
      } else if (!silent) {
        setLoadingHidden(true);
      }
      try {
        const res = await apiClient.getIgnoredClusters({
          entityType: entityFilter,
          limit: HIDDEN_GROUPS_PAGE_SIZE,
          offset,
        });
        setHiddenTotalCount(res.total_count);
        setHiddenClusters((prev) => {
          if (!append) return res.clusters;
          const seen = new Set(prev.map((c) => c.id));
          const merged = [...prev];
          for (const item of res.clusters) {
            if (!seen.has(item.id)) {
              seen.add(item.id);
              merged.push(item);
            }
          }
          return merged;
        });
        commitOverviewUpdate((prev) => ({
          ...prev,
          ignored_cluster_count: res.total_count,
          stats: {
            ...prev.stats,
            ignored_clusters: res.total_count,
          },
        }));
      } catch {
        if (!silent && !append) {
          setHiddenClusters([]);
          setHiddenTotalCount(0);
        }
      } finally {
        if (append) {
          setLoadingMoreHidden(false);
        } else if (!silent) {
          setLoadingHidden(false);
        }
      }
    },
    [entityFilter, commitOverviewUpdate],
  );

  const flushPendingSilentRefresh = useCallback(() => {
    if (inFlightMutationsRef.current === 0 && pendingSilentRefreshRef.current) {
      pendingSilentRefreshRef.current = false;
      void loadOverview({ silent: true });
      if (showHiddenGroupsRef.current) {
        void loadHiddenClusters({ silent: true });
      }
    }
  }, [loadOverview, loadHiddenClusters]);

  const loadPersonDetail = useCallback(async (personId: number) => {
    setLoadingDetail(true);
    setLoadingMorePersonAssets(false);
    loadingMorePersonAssetsRef.current = false;
    try {
      const [detailRes, assetsRes] = await Promise.all([
        apiClient.getPerson(personId),
        apiClient.getPersonAssets(personId, { limit: PERSON_ASSETS_PAGE_SIZE }),
      ]);
      const loadedItems = assetsRes.items ?? [];
      setPersonDetail(detailRes);
      setPersonAssets(loadedItems);
      setPersonAssetsNextCursor(assetsRes.next_cursor ?? null);
      setPersonAssetsTotalCount(assetsRes.total_count ?? loadedItems.length);
      setRenameDraft(detailRes.name);
      setSelectedFaceIds([]);
      lastSelectedFaceIdRef.current = null;
      setSplitNameDraft('');
      setSelectedSuggestionIds([]);
      lastSelectedSuggestionIdRef.current = null;
    } catch {
      setPersonDetail(null);
      setPersonAssets([]);
      setPersonAssetsNextCursor(null);
      setPersonAssetsTotalCount(0);
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  const handleLoadMorePersonAssets = useCallback(async () => {
    if (
      selectedPersonId === null ||
      !personAssetsNextCursor ||
      loadingMorePersonAssetsRef.current
    ) {
      return;
    }
    const targetPersonId = selectedPersonId;
    const cursor = personAssetsNextCursor;
    loadingMorePersonAssetsRef.current = true;
    setLoadingMorePersonAssets(true);
    try {
      const res = await apiClient.getPersonAssets(targetPersonId, {
        cursor,
        limit: PERSON_ASSETS_PAGE_SIZE,
      });
      const incoming = res.items ?? [];
      setPersonAssets((prev) => {
        const seen = new Set(prev.map((a) => a.id));
        const merged = [...prev];
        for (const item of incoming) {
          if (!seen.has(item.id)) {
            seen.add(item.id);
            merged.push(item);
          }
        }
        return merged;
      });
      setPersonAssetsNextCursor(res.next_cursor ?? null);
      if (typeof res.total_count === 'number') {
        setPersonAssetsTotalCount(res.total_count);
      }
    } catch (err) {
      showToast(formatPeopleError(err, 'Failed to load more photos').text, 'error');
    } finally {
      loadingMorePersonAssetsRef.current = false;
      setLoadingMorePersonAssets(false);
    }
  }, [selectedPersonId, personAssetsNextCursor, showToast]);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    if (!showHiddenGroups) return;
    void loadHiddenClusters();
  }, [showHiddenGroups, loadHiddenClusters]);

  useEffect(() => {
    if (refreshSignal === lastRefreshSignalRef.current) return;
    lastRefreshSignalRef.current = refreshSignal;
    if (inFlightMutationsRef.current > 0) {
      pendingSilentRefreshRef.current = true;
      return;
    }
    void loadOverview({ silent: true });
    if (showHiddenGroupsRef.current) {
      void loadHiddenClusters({ silent: true });
    }
  }, [refreshSignal, loadOverview, loadHiddenClusters]);

  const onConsumedInitialPersonRef = useRef(onConsumedInitialPerson);
  onConsumedInitialPersonRef.current = onConsumedInitialPerson;

  useEffect(() => {
    if (initialPersonId !== null && initialPersonId !== undefined) {
      setSelectedPersonId(initialPersonId);
      setDetailTab('photos');
      onConsumedInitialPersonRef.current?.();
    }
  }, [initialPersonId]);

  useEffect(() => {
    setShowAllSuggestions(false);
    setSelectedSuggestionIds([]);
    setConfirmApproveAllSuggestions(false);
    lastSelectedSuggestionIdRef.current = null;
    lastSelectedFaceIdRef.current = null;
    if (selectedPersonId !== null) {
      void loadPersonDetail(selectedPersonId);
    } else {
      setPersonDetail(null);
      setPersonAssets([]);
      setPersonAssetsNextCursor(null);
      setPersonAssetsTotalCount(0);
    }
  }, [selectedPersonId, loadPersonDetail]);

  const handleUndo = useCallback(async () => {
    const batchUuid = overview?.latest_undo_batch_uuid ?? undefined;
    setBusy('undo');
    try {
      const res = await apiClient.undoFaceAction(batchUuid);
      showToast(
        `Undid ${formatUndoAction(res.action_type)} (${res.affected_faces} faces, ${res.affected_people} people)`,
      );
      await loadOverview();
      if (showHiddenGroupsRef.current) {
        await loadHiddenClusters({ silent: true });
      }
      if (selectedPersonId !== null) {
        await loadPersonDetail(selectedPersonId);
      }
    } catch (err) {
      showToast(formatPeopleError(err, 'Undo failed').text, 'error');
    } finally {
      setBusy(null);
    }
  }, [
    overview?.latest_undo_batch_uuid,
    showToast,
    loadOverview,
    loadHiddenClusters,
    selectedPersonId,
    loadPersonDetail,
  ]);

  // Trigger undo when Ctrl+Z signal increments from App's vim router
  useEffect(() => {
    if (undoSignal === lastUndoSignalRef.current) return;
    lastUndoSignalRef.current = undoSignal;
    if (overview?.latest_undo_batch_uuid) {
      void handleUndo();
    }
  }, [undoSignal, overview?.latest_undo_batch_uuid, handleUndo]);

  const toggleSelectPerson = (personId: number) => {
    setSelectedPersonIds((prev) => {
      const next = prev.includes(personId)
        ? prev.filter((id) => id !== personId)
        : [...prev, personId];
      if (next.length > 0 && (!mergeTargetId || !next.includes(mergeTargetId))) {
        setMergeTargetId(next[0]!);
      } else if (next.length === 0) {
        setMergeTargetId(null);
      }
      return next;
    });
  };

  const handleMergeSelected = async () => {
    if (selectedPersonIds.length < 2) return;
    const targetId =
      mergeTargetId && selectedPersonIds.includes(mergeTargetId)
        ? mergeTargetId
        : selectedPersonIds[0]!;
    const sourceIds = selectedPersonIds.filter((id) => id !== targetId);
    const sourceIdSet = new Set(sourceIds);
    setBusy('merge');
    try {
      const res = await apiClient.mergePeople({
        source_person_ids: sourceIds,
        target_person_id: targetId,
      });
      setSelectedPersonIds([]);
      setMergeTargetId(null);
      commitOverviewUpdate((prev) => {
        const withoutSources = prev.people.filter((p) => !sourceIdSet.has(p.id));
        const nextPeople = upsertPersonForFilter(withoutSources, res.target_person, entityFilter);
        const nextClusters = prev.clusters.map((cl) =>
          cl.suggested_person_id !== null && sourceIdSet.has(cl.suggested_person_id)
            ? {
                ...cl,
                suggested_person_id: res.target_person.id,
                suggested_person_name: res.target_person.name,
              }
            : cl,
        );
        return {
          ...prev,
          people: nextPeople,
          clusters: nextClusters,
          latest_undo_batch_uuid: res.batch_uuid,
          stats: {
            ...prev.stats,
            named_people: nextPeople.length,
          },
        };
      });
      showToast(`Merged into "${res.target_person.name}" (Ctrl+Z to undo)`);
    } finally {
      setBusy(null);
    }
  };

  const handleNameCluster = async (
    cluster: FaceClusterOut,
    options: { fromHidden?: boolean } = {},
  ) => {
    const fromHidden = Boolean(options.fromHidden);
    const name = (clusterNameDrafts[cluster.id] ?? '').trim();
    if (!name) return;
    if (pendingClusterIdsRef.current.has(cluster.id)) return;
    const explicitType = clusterEntityDrafts[cluster.id];
    const effectiveType = explicitType ?? cluster.entity_type;
    const sampleFaceIds = getClusterSampleFaceIds(cluster);
    const payload: {
      name: string;
      entity_type?: EntityType;
      sample_face_ids?: number[];
    } =
      effectiveType && (effectiveType === 'pet' || explicitType !== undefined)
        ? { name, entity_type: effectiveType }
        : { name };
    if (sampleFaceIds.length > 0) {
      payload.sample_face_ids = sampleFaceIds;
    }

    const tempId = -(++optimisticIdSeqRef.current);
    const optimisticPerson: PersonSummaryOut = {
      id: tempId,
      name,
      entity_type: effectiveType ?? 'person',
      face_count: cluster.face_count,
      asset_count: cluster.face_count,
      suggestion_count: 0,
      cover_face_id: cluster.sample_faces[0]?.id ?? null,
      cover_crop_url: cluster.sample_faces[0]?.crop_url ?? null,
      is_favorite: false,
      created_at: new Date().toISOString(),
    };

    // 0ms optimistic update: immediately move cluster into Named People & Pets
    setClusterNameDrafts((prev) => ({ ...prev, [cluster.id]: '' }));
    markPersonSaving(tempId, true);
    markClusterPending(cluster.id, true);
    inFlightMutationsRef.current += 1;
    if (fromHidden) {
      setHiddenClusters((prev) => prev.filter((c) => c.id !== cluster.id));
      setHiddenTotalCount((prev) => Math.max(0, prev - 1));
    }
    commitOverviewUpdate((prev) => {
      const nextPeople = upsertPersonForFilter(prev.people, optimisticPerson, entityFilter);
      if (fromHidden) {
        const withHidden = withAdjustedHiddenCount(prev, -1);
        return {
          ...withHidden,
          people: nextPeople,
          stats: {
            ...withHidden.stats,
            named_people: nextPeople.length,
            total_faces: withHidden.stats.total_faces + cluster.face_count,
            assigned_faces: withHidden.stats.assigned_faces + cluster.face_count,
          },
        };
      }
      const nextClusters = prev.clusters.filter((c) => c.id !== cluster.id);
      return {
        ...prev,
        people: nextPeople,
        clusters: nextClusters,
        stats: {
          ...prev.stats,
          named_people: nextPeople.length,
          unnamed_clusters: Math.max(0, prev.stats.unnamed_clusters - 1),
          assigned_faces: prev.stats.assigned_faces + cluster.face_count,
        },
      };
    });

    try {
      const res = await apiClient.nameCluster(cluster.id, payload);
      markPersonSaving(tempId, false);
      const resolvedCid = res.resolved_cluster_id;
      if (
        fromHidden &&
        resolvedCid !== undefined &&
        resolvedCid !== null &&
        resolvedCid !== cluster.id
      ) {
        setHiddenClusters((prev) => prev.filter((c) => c.id !== resolvedCid));
      }
      commitOverviewUpdate((prev) => {
        const withoutTemp = prev.people.filter((p) => p.id !== tempId);
        const nextPeople = upsertPersonForFilter(withoutTemp, res.person, entityFilter);
        const nextClusters =
          !fromHidden &&
          resolvedCid !== undefined &&
          resolvedCid !== null &&
          resolvedCid !== cluster.id
            ? prev.clusters.filter((c) => c.id !== resolvedCid)
            : prev.clusters;
        return {
          ...prev,
          people: nextPeople,
          clusters: nextClusters,
          latest_undo_batch_uuid: res.batch_uuid,
          stats: {
            ...prev.stats,
            named_people: nextPeople.length,
            unnamed_clusters: nextClusters.length,
          },
        };
      });
      showToast(`Named group as "${res.person.name}"`);
    } catch (err) {
      markPersonSaving(tempId, false);
      const formatted = formatPeopleError(err, `Failed to name "${name}"`, {
        clusterAction: true,
      });
      if (formatted.isStaleCluster) {
        commitOverviewUpdate((prev) => {
          const nextPeople = prev.people.filter((p) => p.id !== tempId);
          return {
            ...prev,
            people: nextPeople,
            stats: {
              ...prev.stats,
              named_people: nextPeople.length,
              total_faces: fromHidden
                ? Math.max(0, prev.stats.total_faces - cluster.face_count)
                : prev.stats.total_faces,
              assigned_faces: Math.max(0, prev.stats.assigned_faces - cluster.face_count),
            },
          };
        });
        showToast(formatted.text, 'error');
        void loadOverview({ silent: true });
        if (fromHidden || showHiddenGroupsRef.current) {
          void loadHiddenClusters({ silent: true });
        }
      } else {
        setClusterNameDrafts((prev) => ({ ...prev, [cluster.id]: name }));
        if (fromHidden) {
          setHiddenClusters((prev) => upsertCluster(prev, cluster));
          setHiddenTotalCount((prev) => prev + 1);
        }
        commitOverviewUpdate((prev) => {
          const nextPeople = prev.people.filter((p) => p.id !== tempId);
          if (fromHidden) {
            const withHidden = withAdjustedHiddenCount(prev, 1);
            return {
              ...withHidden,
              people: nextPeople,
              stats: {
                ...withHidden.stats,
                named_people: nextPeople.length,
                total_faces: Math.max(0, withHidden.stats.total_faces - cluster.face_count),
                assigned_faces: Math.max(0, withHidden.stats.assigned_faces - cluster.face_count),
              },
            };
          }
          const nextClusters = upsertCluster(prev.clusters, cluster);
          return {
            ...prev,
            people: nextPeople,
            clusters: nextClusters,
            stats: {
              ...prev.stats,
              named_people: nextPeople.length,
              unnamed_clusters: prev.stats.unnamed_clusters + 1,
              assigned_faces: Math.max(0, prev.stats.assigned_faces - cluster.face_count),
            },
          };
        });
        showToast(formatted.text, 'error');
      }
    } finally {
      markClusterPending(cluster.id, false);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleAssignClusterToExisting = async (
    cluster: FaceClusterOut,
    options: { fromHidden?: boolean; targetPersonId?: number } = {},
  ) => {
    const fromHidden = Boolean(options.fromHidden);
    const hasExplicitTarget = options.targetPersonId !== undefined;
    const rawId = hasExplicitTarget
      ? String(options.targetPersonId)
      : clusterAssignDrafts[cluster.id];
    if (!rawId) return;
    const targetPersonId = hasExplicitTarget ? options.targetPersonId! : Number(rawId);
    if (!Number.isFinite(targetPersonId) || targetPersonId <= 0) return;
    if (pendingClusterIdsRef.current.has(cluster.id)) return;
    const prevTarget = overviewRef.current?.people.find((p) => p.id === targetPersonId) ?? null;
    const sampleFaceIds = getClusterSampleFaceIds(cluster);
    const payload: { person_id: number; sample_face_ids?: number[] } = {
      person_id: targetPersonId,
    };
    if (sampleFaceIds.length > 0) {
      payload.sample_face_ids = sampleFaceIds;
    }

    // 0ms optimistic update: immediately hide cluster & bump target person's counts
    if (!hasExplicitTarget) {
      setClusterAssignDrafts((prev) => ({ ...prev, [cluster.id]: '' }));
    }
    markPersonSaving(targetPersonId, true);
    markClusterPending(cluster.id, true);
    inFlightMutationsRef.current += 1;
    if (fromHidden) {
      setHiddenClusters((prev) => prev.filter((c) => c.id !== cluster.id));
      setHiddenTotalCount((prev) => Math.max(0, prev - 1));
    }
    commitOverviewUpdate((prev) => {
      const nextPeople = sortPeopleList(
        prev.people.map((p) =>
          p.id === targetPersonId
            ? {
                ...p,
                face_count: p.face_count + cluster.face_count,
                asset_count: p.asset_count + cluster.face_count,
              }
            : p,
        ),
      );
      if (fromHidden) {
        const withHidden = withAdjustedHiddenCount(prev, -1);
        return {
          ...withHidden,
          people: nextPeople,
          stats: {
            ...withHidden.stats,
            total_faces: withHidden.stats.total_faces + cluster.face_count,
            assigned_faces: withHidden.stats.assigned_faces + cluster.face_count,
          },
        };
      }
      const nextClusters = prev.clusters.filter((c) => c.id !== cluster.id);
      return {
        ...prev,
        people: nextPeople,
        clusters: nextClusters,
        stats: {
          ...prev.stats,
          unnamed_clusters: Math.max(0, prev.stats.unnamed_clusters - 1),
          assigned_faces: prev.stats.assigned_faces + cluster.face_count,
        },
      };
    });

    try {
      const res = await apiClient.nameCluster(cluster.id, payload);
      markPersonSaving(targetPersonId, false);
      const resolvedCid = res.resolved_cluster_id;
      if (
        fromHidden &&
        resolvedCid !== undefined &&
        resolvedCid !== null &&
        resolvedCid !== cluster.id
      ) {
        setHiddenClusters((prev) => prev.filter((c) => c.id !== resolvedCid));
      }
      commitOverviewUpdate((prev) => {
        const nextPeople = upsertPersonForFilter(prev.people, res.person, entityFilter);
        const nextClusters =
          !fromHidden &&
          resolvedCid !== undefined &&
          resolvedCid !== null &&
          resolvedCid !== cluster.id
            ? prev.clusters.filter((c) => c.id !== resolvedCid)
            : prev.clusters;
        return {
          ...prev,
          people: nextPeople,
          clusters: nextClusters,
          latest_undo_batch_uuid: res.batch_uuid,
          stats: {
            ...prev.stats,
            named_people: nextPeople.length,
            unnamed_clusters: nextClusters.length,
          },
        };
      });
      showToast(`Added face group to "${res.person.name}"`);
    } catch (err) {
      markPersonSaving(targetPersonId, false);
      const formatted = formatPeopleError(err, 'Failed to assign group', {
        clusterAction: true,
      });
      if (formatted.isStaleCluster) {
        showToast(formatted.text, 'error');
        void loadOverview({ silent: true });
        if (fromHidden || showHiddenGroupsRef.current) {
          void loadHiddenClusters({ silent: true });
        }
      } else {
        if (!hasExplicitTarget) {
          setClusterAssignDrafts((prev) => ({ ...prev, [cluster.id]: rawId }));
        }
        if (fromHidden) {
          setHiddenClusters((prev) => upsertCluster(prev, cluster));
          setHiddenTotalCount((prev) => prev + 1);
        }
        commitOverviewUpdate((prev) => {
          const nextPeople = sortPeopleList(
            prev.people.map((p) =>
              p.id === targetPersonId
                ? prevTarget ?? {
                    ...p,
                    face_count: Math.max(0, p.face_count - cluster.face_count),
                    asset_count: Math.max(0, p.asset_count - cluster.face_count),
                  }
                : p,
            ),
          );
          if (fromHidden) {
            const withHidden = withAdjustedHiddenCount(prev, 1);
            return {
              ...withHidden,
              people: nextPeople,
              stats: {
                ...withHidden.stats,
                total_faces: Math.max(0, withHidden.stats.total_faces - cluster.face_count),
                assigned_faces: Math.max(0, withHidden.stats.assigned_faces - cluster.face_count),
              },
            };
          }
          const nextClusters = upsertCluster(prev.clusters, cluster);
          return {
            ...prev,
            people: nextPeople,
            clusters: nextClusters,
            stats: {
              ...prev.stats,
              unnamed_clusters: prev.stats.unnamed_clusters + 1,
              assigned_faces: Math.max(0, prev.stats.assigned_faces - cluster.face_count),
            },
          };
        });
        showToast(formatted.text, 'error');
      }
    } finally {
      markClusterPending(cluster.id, false);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleIgnoreCluster = async (clusterId: number) => {
    if (pendingClusterIdsRef.current.has(clusterId)) return;
    const ignoredCluster = overviewRef.current?.clusters.find((c) => c.id === clusterId) ?? null;
    const sampleFaceIds = ignoredCluster ? getClusterSampleFaceIds(ignoredCluster) : [];

    // 0ms optimistic update: immediately hide ignored cluster & increment Hidden Groups count
    markClusterPending(clusterId, true);
    inFlightMutationsRef.current += 1;
    if (showHiddenGroupsRef.current && ignoredCluster) {
      setHiddenClusters((prev) => upsertCluster(prev, ignoredCluster));
      setHiddenTotalCount((prev) => prev + 1);
    }
    commitOverviewUpdate((prev) => {
      const nextClusters = prev.clusters.filter((c) => c.id !== clusterId);
      const withHidden = withAdjustedHiddenCount(prev, 1);
      return {
        ...withHidden,
        clusters: nextClusters,
        stats: {
          ...withHidden.stats,
          unnamed_clusters: Math.max(0, withHidden.stats.unnamed_clusters - 1),
          total_faces: Math.max(
            0,
            withHidden.stats.total_faces - (ignoredCluster?.face_count ?? 0),
          ),
        },
      };
    });

    try {
      const res =
        sampleFaceIds.length > 0
          ? await apiClient.ignoreCluster(clusterId, { sample_face_ids: sampleFaceIds })
          : await apiClient.ignoreCluster(clusterId);
      const resolvedCid = res.resolved_cluster_id;
      commitOverviewUpdate((prev) => {
        const nextClusters =
          resolvedCid !== undefined && resolvedCid !== null && resolvedCid !== clusterId
            ? prev.clusters.filter((c) => c.id !== resolvedCid)
            : prev.clusters;
        return {
          ...prev,
          clusters: nextClusters,
          latest_undo_batch_uuid: res.batch_uuid,
          stats: {
            ...prev.stats,
            unnamed_clusters: nextClusters.length,
          },
        };
      });
      showToast('Face group hidden (Ctrl+Z to undo)');
    } catch (err) {
      const formatted = formatPeopleError(err, 'Failed to hide face group', {
        clusterAction: true,
      });
      if (formatted.isStaleCluster) {
        if (showHiddenGroupsRef.current && ignoredCluster) {
          setHiddenClusters((prev) => prev.filter((c) => c.id !== ignoredCluster.id));
          setHiddenTotalCount((prev) => Math.max(0, prev - 1));
        }
        showToast(formatted.text, 'error');
        void loadOverview({ silent: true });
        if (showHiddenGroupsRef.current) {
          void loadHiddenClusters({ silent: true });
        }
      } else {
        if (showHiddenGroupsRef.current && ignoredCluster) {
          setHiddenClusters((prev) => prev.filter((c) => c.id !== ignoredCluster.id));
          setHiddenTotalCount((prev) => Math.max(0, prev - 1));
        }
        if (ignoredCluster) {
          commitOverviewUpdate((prev) => {
            const withHidden = withAdjustedHiddenCount(prev, -1);
            return {
              ...withHidden,
              clusters: upsertCluster(withHidden.clusters, ignoredCluster),
              stats: {
                ...withHidden.stats,
                unnamed_clusters: withHidden.stats.unnamed_clusters + 1,
                total_faces: withHidden.stats.total_faces + ignoredCluster.face_count,
              },
            };
          });
        }
        showToast(formatted.text, 'error');
      }
    } finally {
      markClusterPending(clusterId, false);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleRestoreCluster = async (cluster: FaceClusterOut) => {
    if (pendingClusterIdsRef.current.has(cluster.id)) return;
    const sampleFaceIds = getClusterSampleFaceIds(cluster);

    // 0ms optimistic update: remove from Hidden list, decrement hidden count, insert into Unnamed Face Groups
    markClusterPending(cluster.id, true);
    inFlightMutationsRef.current += 1;
    setHiddenClusters((prev) => prev.filter((c) => c.id !== cluster.id));
    setHiddenTotalCount((prev) => Math.max(0, prev - 1));
    commitOverviewUpdate((prev) => {
      const withHidden = withAdjustedHiddenCount(prev, -1);
      const nextClusters = upsertCluster(withHidden.clusters, cluster);
      return {
        ...withHidden,
        clusters: nextClusters,
        stats: {
          ...withHidden.stats,
          unnamed_clusters: nextClusters.length,
          total_faces: withHidden.stats.total_faces + cluster.face_count,
        },
      };
    });

    try {
      const res =
        sampleFaceIds.length > 0
          ? await apiClient.unignoreCluster(cluster.id, { sample_face_ids: sampleFaceIds })
          : await apiClient.unignoreCluster(cluster.id);
      const restored = res.cluster ?? cluster;
      commitOverviewUpdate((prev) => {
        const withoutRequested = prev.clusters.filter((c) => c.id !== cluster.id);
        const nextClusters = upsertCluster(withoutRequested, restored);
        return {
          ...prev,
          clusters: nextClusters,
          latest_undo_batch_uuid: res.batch_uuid,
          stats: {
            ...prev.stats,
            unnamed_clusters: nextClusters.length,
          },
        };
      });
      showToast('Face group restored to Unnamed Face Groups (Ctrl+Z to undo)');
    } catch (err) {
      const formatted = formatPeopleError(err, 'Failed to restore face group', {
        clusterAction: true,
      });
      if (formatted.isStaleCluster) {
        commitOverviewUpdate((prev) => {
          const nextClusters = prev.clusters.filter((c) => c.id !== cluster.id);
          return {
            ...prev,
            clusters: nextClusters,
            stats: {
              ...prev.stats,
              unnamed_clusters: nextClusters.length,
              total_faces: Math.max(0, prev.stats.total_faces - cluster.face_count),
            },
          };
        });
        showToast(formatted.text, 'error');
        void loadOverview({ silent: true });
        void loadHiddenClusters({ silent: true });
      } else {
        setHiddenClusters((prev) => upsertCluster(prev, cluster));
        setHiddenTotalCount((prev) => prev + 1);
        commitOverviewUpdate((prev) => {
          const withHidden = withAdjustedHiddenCount(prev, 1);
          const nextClusters = withHidden.clusters.filter((c) => c.id !== cluster.id);
          return {
            ...withHidden,
            clusters: nextClusters,
            stats: {
              ...withHidden.stats,
              unnamed_clusters: nextClusters.length,
              total_faces: Math.max(0, withHidden.stats.total_faces - cluster.face_count),
            },
          };
        });
        showToast(formatted.text, 'error');
      }
    } finally {
      markClusterPending(cluster.id, false);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const renderMaybeSuggestionPill = (
    cluster: FaceClusterOut,
    options: { fromHidden?: boolean } = {},
  ) => {
    const { fromHidden = false } = options;
    if (!cluster.suggested_person_name) return null;
    if (cluster.suggested_person_id == null) {
      return (
        <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]">
          Maybe {cluster.suggested_person_name}
        </span>
      );
    }
    const suggestedPersonId = cluster.suggested_person_id;
    const itemLabel =
      cluster.entity_type === 'pet'
        ? cluster.face_count === 1
          ? 'photo'
          : 'photos'
        : cluster.face_count === 1
          ? 'face'
          : 'faces';
    const actionLabel = `Assign all ${cluster.face_count} ${itemLabel} to ${cluster.suggested_person_name}`;
    const isPending = busy !== null || pendingClusterIds.includes(cluster.id);
    return (
      <button
        type="button"
        data-testid={
          fromHidden
            ? `hidden-cluster-maybe-btn-${cluster.id}`
            : `cluster-maybe-btn-${cluster.id}`
        }
        disabled={isPending}
        title={actionLabel}
        aria-label={actionLabel}
        onClick={() =>
          void handleAssignClusterToExisting(cluster, {
            fromHidden,
            targetPersonId: suggestedPersonId,
          })
        }
        className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/20 hover:border-[var(--mm-warning)] focus:outline-none focus:ring-1 focus:ring-[var(--mm-warning)] cursor-pointer transition disabled:opacity-50 disabled:cursor-not-allowed"
      >
        <UserCheck className="w-3 h-3 shrink-0" />
        <span>Maybe {cluster.suggested_person_name}</span>
      </button>
    );
  };

  const handleToggleFavorite = async (person: {
    id: number;
    name: string;
    is_favorite: boolean;
  }) => {
    if (person.id < 0) return;
    const nextFavorite = !person.is_favorite;
    const prevFavorite = person.is_favorite;

    // 0ms optimistic toggle + re-sort (favorites first)
    inFlightMutationsRef.current += 1;
    commitOverviewUpdate((prev) => ({
      ...prev,
      people: sortPeopleList(
        prev.people.map((p) =>
          p.id === person.id ? { ...p, is_favorite: nextFavorite } : p,
        ),
      ),
    }));
    setPersonDetail((prev) =>
      prev && prev.id === person.id ? { ...prev, is_favorite: nextFavorite } : prev,
    );

    try {
      const updated = await apiClient.updatePerson(person.id, { is_favorite: nextFavorite });
      commitOverviewUpdate((prev) => ({
        ...prev,
        people: upsertPersonForFilter(prev.people, updated, entityFilter),
      }));
      setPersonDetail((prev) =>
        prev && prev.id === updated.id
          ? { ...prev, is_favorite: updated.is_favorite }
          : prev,
      );
      showToast(
        updated.is_favorite
          ? `Pinned "${updated.name}" to favorites`
          : `Unpinned "${updated.name}"`,
      );
    } catch (err) {
      commitOverviewUpdate((prev) => ({
        ...prev,
        people: sortPeopleList(
          prev.people.map((p) =>
            p.id === person.id ? { ...p, is_favorite: prevFavorite } : p,
          ),
        ),
      }));
      setPersonDetail((prev) =>
        prev && prev.id === person.id ? { ...prev, is_favorite: prevFavorite } : prev,
      );
      showToast(formatPeopleError(err, 'Failed to update favorite').text, 'error');
    } finally {
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleToggleClusterSelect = useCallback(
    (clusterId: number, shiftKey: boolean) => {
      const currentClusters = overviewRef.current?.clusters ?? [];
      if (shiftKey && lastSelectedClusterIdRef.current !== null) {
        const anchorIdx = currentClusters.findIndex(
          (c) => c.id === lastSelectedClusterIdRef.current,
        );
        const targetIdx = currentClusters.findIndex((c) => c.id === clusterId);
        if (anchorIdx >= 0 && targetIdx >= 0) {
          const start = Math.min(anchorIdx, targetIdx);
          const end = Math.max(anchorIdx, targetIdx);
          const rangeIds = currentClusters.slice(start, end + 1).map((c) => c.id);
          setSelectedClusterIds((prev) => {
            const merged = new Set(prev);
            for (const id of rangeIds) merged.add(id);
            return Array.from(merged);
          });
          lastSelectedClusterIdRef.current = clusterId;
          return;
        }
      }
      setSelectedClusterIds((prev) =>
        prev.includes(clusterId)
          ? prev.filter((id) => id !== clusterId)
          : [...prev, clusterId],
      );
      lastSelectedClusterIdRef.current = clusterId;
    },
    [],
  );

  const handleBatchIgnoreClusters = async () => {
    const currentClusters = overviewRef.current?.clusters ?? [];
    const targetIdSet = new Set(selectedClusterIds);
    const targets = currentClusters.filter(
      (c) => targetIdSet.has(c.id) && !pendingClusterIdsRef.current.has(c.id),
    );
    if (targets.length === 0) return;

    const removedIdSet = new Set(targets.map((c) => c.id));
    const totalRemovedFaces = targets.reduce((acc, c) => acc + c.face_count, 0);

    // 0ms optimistic removal of all selected unnamed groups
    setSelectedClusterIds([]);
    lastSelectedClusterIdRef.current = null;
    for (const c of targets) {
      markClusterPending(c.id, true);
    }
    setBusy('batch-ignore-clusters');
    inFlightMutationsRef.current += 1;

    if (showHiddenGroupsRef.current) {
      setHiddenClusters((prev) => {
        let next = prev;
        for (const c of targets) next = upsertCluster(next, c);
        return next;
      });
      setHiddenTotalCount((prev) => prev + targets.length);
    }

    commitOverviewUpdate((prev) => {
      const nextClusters = prev.clusters.filter((c) => !removedIdSet.has(c.id));
      const withHidden = withAdjustedHiddenCount(prev, targets.length);
      return {
        ...withHidden,
        clusters: nextClusters,
        stats: {
          ...withHidden.stats,
          unnamed_clusters: Math.max(0, withHidden.stats.unnamed_clusters - targets.length),
          total_faces: Math.max(0, withHidden.stats.total_faces - totalRemovedFaces),
        },
      };
    });

    const failedToRestore: FaceClusterOut[] = [];
    let succeededCount = 0;
    let lastBatchUuid: string | null = null;
    let sawStaleError = false;
    let lastErrorMessage: string | null = null;

    try {
      for (const cluster of targets) {
        const sampleFaceIds = getClusterSampleFaceIds(cluster);
        try {
          const res =
            sampleFaceIds.length > 0
              ? await apiClient.ignoreCluster(cluster.id, { sample_face_ids: sampleFaceIds })
              : await apiClient.ignoreCluster(cluster.id);
          succeededCount += 1;
          if (res.batch_uuid) {
            lastBatchUuid = res.batch_uuid;
          }
          const resolvedCid = res.resolved_cluster_id;
          if (resolvedCid !== undefined && resolvedCid !== null && resolvedCid !== cluster.id) {
            commitOverviewUpdate((prev) => {
              const nextClusters = prev.clusters.filter((c) => c.id !== resolvedCid);
              return {
                ...prev,
                clusters: nextClusters,
                stats: { ...prev.stats, unnamed_clusters: nextClusters.length },
              };
            });
          }
        } catch (err) {
          const formatted = formatPeopleError(err, 'Failed to hide face group', {
            clusterAction: true,
          });
          lastErrorMessage = formatted.text;
          if (formatted.isStaleCluster) {
            sawStaleError = true;
            if (showHiddenGroupsRef.current) {
              setHiddenClusters((prev) => prev.filter((c) => c.id !== cluster.id));
              setHiddenTotalCount((prev) => Math.max(0, prev - 1));
            }
          } else {
            failedToRestore.push(cluster);
          }
        } finally {
          markClusterPending(cluster.id, false);
        }
      }

      if (failedToRestore.length > 0) {
        const failedFaces = failedToRestore.reduce((acc, c) => acc + c.face_count, 0);
        const failedIds = new Set(failedToRestore.map((c) => c.id));
        if (showHiddenGroupsRef.current) {
          setHiddenClusters((prev) => prev.filter((c) => !failedIds.has(c.id)));
          setHiddenTotalCount((prev) => Math.max(0, prev - failedToRestore.length));
        }
        commitOverviewUpdate((prev) => {
          const withHidden = withAdjustedHiddenCount(prev, -failedToRestore.length);
          let nextClusters = withHidden.clusters;
          for (const c of failedToRestore) {
            nextClusters = upsertCluster(nextClusters, c);
          }
          return {
            ...withHidden,
            clusters: nextClusters,
            latest_undo_batch_uuid: lastBatchUuid ?? withHidden.latest_undo_batch_uuid,
            stats: {
              ...withHidden.stats,
              unnamed_clusters: nextClusters.length,
              total_faces: withHidden.stats.total_faces + failedFaces,
            },
          };
        });
        showToast(
          lastErrorMessage ??
            `Hidden ${succeededCount} of ${targets.length} groups (${failedToRestore.length} failed)`,
          'error',
        );
      } else {
        if (lastBatchUuid) {
          commitOverviewUpdate((prev) => ({
            ...prev,
            latest_undo_batch_uuid: lastBatchUuid,
            stats: { ...prev.stats, unnamed_clusters: prev.clusters.length },
          }));
        }
        if (sawStaleError) {
          showToast(
            lastErrorMessage ?? 'Some face groups changed while hiding. The list has been refreshed.',
            'error',
          );
          void loadOverview({ silent: true });
          if (showHiddenGroupsRef.current) {
            void loadHiddenClusters({ silent: true });
          }
        } else {
          showToast(
            `Hidden ${succeededCount} face ${succeededCount === 1 ? 'group' : 'groups'} (Ctrl+Z to undo last)`,
          );
        }
      }
    } finally {
      setBusy(null);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleRecluster = async () => {
    setBusy('recluster');
    try {
      await apiClient.reclusterFaces();
      showToast('Grouping unnamed faces…');
      await loadOverview();
    } finally {
      setBusy(null);
    }
  };

  const handleRenamePerson = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!personDetail) return;
    const trimmed = renameDraft.trim();
    if (!trimmed) return;
    setBusy('rename');
    try {
      const updated = await apiClient.updatePerson(personDetail.id, { name: trimmed });
      setEditingName(false);
      setPersonDetail((prev) =>
        prev && prev.id === updated.id
          ? {
              ...prev,
              name: updated.name,
              cover_face_id: updated.cover_face_id,
              cover_crop_url: updated.cover_crop_url,
              is_favorite: updated.is_favorite,
            }
          : prev,
      );
      setRenameDraft(updated.name);
      commitOverviewUpdate((prev) => ({
        ...prev,
        people: upsertPersonForFilter(prev.people, updated, entityFilter),
      }));
      showToast(`Renamed to "${updated.name}"`);
    } finally {
      setBusy(null);
    }
  };

  const handleConfirmSuggestion = async (faceId: number) => {
    if (!personDetail) return;
    setBusy(`confirm-${faceId}`);
    try {
      await apiClient.confirmFace(faceId);
      showToast('Confirmed face suggestion');
      await Promise.all([loadOverview(), loadPersonDetail(personDetail.id)]);
    } finally {
      setBusy(null);
    }
  };

  const handleRejectFace = async (faceId: number) => {
    if (!personDetail) return;
    setBusy(`reject-${faceId}`);
    try {
      await apiClient.rejectFace(faceId, { person_id: personDetail.id });
      showToast(`Marked "Not ${personDetail.name}" (won't suggest again)`);
      await Promise.all([loadOverview(), loadPersonDetail(personDetail.id)]);
    } finally {
      setBusy(null);
    }
  };

  const handleToggleSuggestionSelect = useCallback(
    (faceId: number, shiftKey: boolean) => {
      const allSuggestions = personDetail?.suggestions ?? [];
      if (shiftKey && lastSelectedSuggestionIdRef.current !== null) {
        const anchorIdx = allSuggestions.findIndex(
          (f) => f.id === lastSelectedSuggestionIdRef.current,
        );
        const targetIdx = allSuggestions.findIndex((f) => f.id === faceId);
        if (anchorIdx >= 0 && targetIdx >= 0) {
          const start = Math.min(anchorIdx, targetIdx);
          const end = Math.max(anchorIdx, targetIdx);
          const rangeIds = allSuggestions.slice(start, end + 1).map((f) => f.id);
          setSelectedSuggestionIds((prev) => {
            const merged = new Set(prev);
            for (const id of rangeIds) merged.add(id);
            return Array.from(merged);
          });
          lastSelectedSuggestionIdRef.current = faceId;
          return;
        }
      }
      setSelectedSuggestionIds((prev) =>
        prev.includes(faceId) ? prev.filter((id) => id !== faceId) : [...prev, faceId],
      );
      lastSelectedSuggestionIdRef.current = faceId;
    },
    [personDetail?.suggestions],
  );

  const handleSelectAllSuggestions = useCallback(() => {
    if (!personDetail) return;
    setSelectedSuggestionIds(personDetail.suggestions.map((f) => f.id));
    lastSelectedSuggestionIdRef.current =
      personDetail.suggestions[personDetail.suggestions.length - 1]?.id ?? null;
  }, [personDetail]);

  const handleClearSuggestionSelection = useCallback(() => {
    setSelectedSuggestionIds([]);
    lastSelectedSuggestionIdRef.current = null;
  }, []);

  const runSuggestionBatchAction = async (
    mode: 'confirm' | 'reject',
    faceIds: number[] | null,
  ) => {
    if (!personDetail) return;
    const personId = personDetail.id;
    const targetIds =
      faceIds === null ? personDetail.suggestions.map((f) => f.id) : faceIds;
    if (targetIds.length === 0) return;

    const targetSet = new Set(targetIds);
    const removedCount = personDetail.suggestions.filter((f) => targetSet.has(f.id)).length;
    const prevDetail = personDetail;
    const prevSelected = selectedSuggestionIds;
    const prevOverview = overviewRef.current;

    // 0ms optimistic removal from Review Suggestions + live count updates
    setSelectedSuggestionIds((prev) => prev.filter((id) => !targetSet.has(id)));
    if (lastSelectedSuggestionIdRef.current !== null && targetSet.has(lastSelectedSuggestionIdRef.current)) {
      lastSelectedSuggestionIdRef.current = null;
    }
    setPersonDetail((prev) => {
      if (!prev || prev.id !== personId) return prev;
      return {
        ...prev,
        suggestions: prev.suggestions.filter((f) => !targetSet.has(f.id)),
        suggestion_count: Math.max(0, prev.suggestion_count - removedCount),
        face_count: mode === 'confirm' ? prev.face_count + removedCount : prev.face_count,
      };
    });
    commitOverviewUpdate((prev) => ({
      ...prev,
      people: prev.people.map((p) =>
        p.id === personId
          ? {
              ...p,
              suggestion_count: Math.max(0, p.suggestion_count - removedCount),
              face_count: mode === 'confirm' ? p.face_count + removedCount : p.face_count,
            }
          : p,
      ),
      stats: {
        ...prev.stats,
        suggested_faces: Math.max(0, prev.stats.suggested_faces - removedCount),
        assigned_faces:
          mode === 'confirm'
            ? prev.stats.assigned_faces + removedCount
            : prev.stats.assigned_faces,
      },
    }));

    const busyKey = `${mode}-${faceIds === null ? 'all' : 'selected'}`;
    setBusy(busyKey);
    inFlightMutationsRef.current += 1;
    try {
      if (mode === 'confirm') {
        const res =
          faceIds === null
            ? await apiClient.confirmAllPersonSuggestions(personId)
            : await apiClient.confirmPersonSuggestions(personId, targetIds);
        const count = res.confirmed_count;
        if (res.person) {
          const updatedPerson = res.person;
          setPersonDetail((prev) =>
            prev && prev.id === personId
              ? {
                  ...prev,
                  face_count: updatedPerson.face_count,
                  asset_count: updatedPerson.asset_count,
                  suggestion_count: updatedPerson.suggestion_count,
                }
              : prev,
          );
          commitOverviewUpdate((prev) => ({
            ...prev,
            people: upsertPersonForFilter(prev.people, updatedPerson, entityFilter),
            latest_undo_batch_uuid: res.batch_uuid ?? prev.latest_undo_batch_uuid,
          }));
        } else if (res.batch_uuid) {
          commitOverviewUpdate((prev) => ({
            ...prev,
            latest_undo_batch_uuid: res.batch_uuid ?? prev.latest_undo_batch_uuid,
          }));
        }
        showToast(
          `Confirmed ${count} suggestion${count === 1 ? '' : 's'} (Ctrl+Z to undo)`,
        );
        // Refresh photos & recent_faces quietly in background so confirmed faces appear in Photos/Faces tabs
        void Promise.all([
          apiClient.getPerson(personId),
          apiClient.getPersonAssets(personId, { limit: PERSON_ASSETS_PAGE_SIZE }),
        ])
          .then(([freshDetail, freshAssets]) => {
            setPersonDetail((prev) => (prev && prev.id === personId ? freshDetail : prev));
            const items = freshAssets.items ?? [];
            setPersonAssets(items);
            setPersonAssetsNextCursor(freshAssets.next_cursor ?? null);
            setPersonAssetsTotalCount(freshAssets.total_count ?? items.length);
          })
          .catch(() => {});
      } else {
        const res = await apiClient.rejectPersonSuggestions(
          personId,
          faceIds === null ? undefined : targetIds,
        );
        const count = res.rejected_count;
        if (res.person) {
          const updatedPerson = res.person;
          setPersonDetail((prev) =>
            prev && prev.id === personId
              ? {
                  ...prev,
                  face_count: updatedPerson.face_count,
                  asset_count: updatedPerson.asset_count,
                  suggestion_count: updatedPerson.suggestion_count,
                }
              : prev,
          );
          commitOverviewUpdate((prev) => ({
            ...prev,
            people: upsertPersonForFilter(prev.people, updatedPerson, entityFilter),
            latest_undo_batch_uuid: res.batch_uuid ?? prev.latest_undo_batch_uuid,
          }));
        } else if (res.batch_uuid) {
          commitOverviewUpdate((prev) => ({
            ...prev,
            latest_undo_batch_uuid: res.batch_uuid ?? prev.latest_undo_batch_uuid,
          }));
        }
        showToast(
          `Rejected ${count} suggestion${count === 1 ? '' : 's'} — won't suggest again (Ctrl+Z to undo)`,
        );
      }
    } catch (err) {
      // Clean rollback on failure
      setPersonDetail((prev) => (prev && prev.id === personId ? prevDetail : prev));
      setSelectedSuggestionIds(prevSelected);
      if (prevOverview) {
        overviewRef.current = prevOverview;
        setOverview(prevOverview);
      }
      showToast(
        formatPeopleError(
          err,
          mode === 'confirm' ? 'Failed to confirm suggestions' : 'Failed to reject suggestions',
        ).text,
        'error',
      );
    } finally {
      setBusy(null);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handleConfirmAllSuggestions = () => runSuggestionBatchAction('confirm', null);
  const handleConfirmSelectedSuggestions = () =>
    runSuggestionBatchAction('confirm', selectedSuggestionIds);
  const handleRejectSelectedSuggestions = () =>
    runSuggestionBatchAction('reject', selectedSuggestionIds);
  const handleRejectAllSuggestions = () => runSuggestionBatchAction('reject', null);

  const handleConfirmAllGlobalSuggestions = async () => {
    const prevOverview = overviewRef.current;
    if (!prevOverview) return;
    const clearedTotal = prevOverview.people.reduce((acc, p) => acc + p.suggestion_count, 0);
    const pendingTotal = clearedTotal > 0 ? clearedTotal : prevOverview.stats.suggested_faces;
    if (pendingTotal <= 0) return;

    setConfirmApproveAllSuggestions(false);
    setBusy('confirm-all-global');
    inFlightMutationsRef.current += 1;

    // 0ms optimistic update: clear suggestion badges & bump face counts immediately
    commitOverviewUpdate((prev) => {
      const prevCleared = prev.people.reduce((acc, p) => acc + p.suggestion_count, 0);
      const delta = prevCleared > 0 ? prevCleared : prev.stats.suggested_faces;
      return {
        ...prev,
        people: sortPeopleList(
          prev.people.map((p) =>
            p.suggestion_count > 0
              ? {
                  ...p,
                  face_count: p.face_count + p.suggestion_count,
                  suggestion_count: 0,
                }
              : p,
          ),
        ),
        stats: {
          ...prev.stats,
          suggested_faces: Math.max(0, prev.stats.suggested_faces - delta),
          assigned_faces: prev.stats.assigned_faces + delta,
        },
      };
    });

    try {
      const res = await apiClient.confirmAllSuggestions(entityFilter);
      const updatedPeople = res.updated_people ?? [];
      commitOverviewUpdate((prev) => {
        let nextPeople = prev.people;
        for (const updated of updatedPeople) {
          nextPeople = upsertPersonForFilter(nextPeople, updated, entityFilter);
        }
        return {
          ...prev,
          people: nextPeople,
          latest_undo_batch_uuid: res.batch_uuid ?? prev.latest_undo_batch_uuid,
          stats: {
            ...prev.stats,
            suggested_faces: Math.max(
              0,
              prevOverview.stats.suggested_faces - res.confirmed_count,
            ),
            assigned_faces: prevOverview.stats.assigned_faces + res.confirmed_count,
          },
        };
      });
      if (res.confirmed_count === 0) {
        showToast('No pending face suggestions to approve');
      } else {
        const hasPets = updatedPeople.some((p) => p.entity_type === 'pet');
        const hasPeople = updatedPeople.some((p) => (p.entity_type ?? 'person') === 'person');
        const entityNoun =
          entityFilter === 'pet' || (hasPets && !hasPeople)
            ? res.affected_people_count === 1
              ? 'pet'
              : 'pets'
            : hasPets && hasPeople
              ? 'people & pets'
              : res.affected_people_count === 1
                ? 'person'
                : 'people';
        showToast(
          `Approved ${res.confirmed_count.toLocaleString()} suggestion${res.confirmed_count === 1 ? '' : 's'} across ${res.affected_people_count.toLocaleString()} ${entityNoun} (Ctrl+Z to undo)`,
        );
      }
    } catch (err) {
      // Clean rollback on failure
      overviewRef.current = prevOverview;
      setOverview(prevOverview);
      if (entityFilter === 'all') {
        onPeopleChanged?.(prevOverview.people);
      }
      showToast(formatPeopleError(err, 'Failed to approve all suggestions').text, 'error');
    } finally {
      setBusy(null);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      flushPendingSilentRefresh();
    }
  };

  const handlePinExemplar = async (faceId: number, setAsCover = false) => {
    if (!personDetail) return;
    setBusy(`pin-${faceId}`);
    try {
      const updated = await apiClient.pinPersonExemplar(personDetail.id, {
        face_id: faceId,
        set_as_cover: setAsCover,
      });
      setPersonDetail(updated);
      commitOverviewUpdate((prev) => ({
        ...prev,
        people: upsertPersonForFilter(prev.people, updated, entityFilter),
      }));
      showToast(
        setAsCover
          ? 'Updated cover photo & pinned reference face'
          : 'Pinned as reference face (helps recognize across ages)',
      );
    } finally {
      setBusy(null);
    }
  };

  const handleIgnoreFace = async (faceId: number) => {
    if (!personDetail) return;
    setBusy(`ignore-${faceId}`);
    try {
      await apiClient.ignoreFace(faceId);
      showToast('Hidden as not a face');
      await Promise.all([loadOverview(), loadPersonDetail(personDetail.id)]);
    } finally {
      setBusy(null);
    }
  };

  const handleToggleFaceSelect = useCallback(
    (faceId: number, shiftKey: boolean) => {
      const allFaces = personDetail?.recent_faces ?? [];
      if (shiftKey && lastSelectedFaceIdRef.current !== null) {
        const anchorIdx = allFaces.findIndex((f) => f.id === lastSelectedFaceIdRef.current);
        const targetIdx = allFaces.findIndex((f) => f.id === faceId);
        if (anchorIdx >= 0 && targetIdx >= 0) {
          const start = Math.min(anchorIdx, targetIdx);
          const end = Math.max(anchorIdx, targetIdx);
          const rangeIds = allFaces.slice(start, end + 1).map((f) => f.id);
          setSelectedFaceIds((prev) => {
            const merged = new Set(prev);
            for (const id of rangeIds) merged.add(id);
            return Array.from(merged);
          });
          lastSelectedFaceIdRef.current = faceId;
          return;
        }
      }
      setSelectedFaceIds((prev) =>
        prev.includes(faceId) ? prev.filter((id) => id !== faceId) : [...prev, faceId],
      );
      lastSelectedFaceIdRef.current = faceId;
    },
    [personDetail?.recent_faces],
  );

  const handleSplitSelectedFaces = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!personDetail || selectedFaceIds.length === 0) return;
    setBusy('split');
    try {
      const res = await apiClient.splitPerson(personDetail.id, {
        face_ids: selectedFaceIds,
        new_person_name: splitNameDraft.trim() || undefined,
        add_negative_constraint: splitAddNegative,
      });
      showToast(
        res.new_person
          ? `Split ${selectedFaceIds.length} face(s) into "${res.new_person.name}" (Ctrl+Z to undo)`
          : `Split ${selectedFaceIds.length} face(s) (Ctrl+Z to undo)`,
      );
      setSelectedFaceIds([]);
      lastSelectedFaceIdRef.current = null;
      setSplitNameDraft('');
      await Promise.all([loadOverview(), loadPersonDetail(personDetail.id)]);
    } finally {
      setBusy(null);
    }
  };

  const people = overview?.people ?? [];
  const peopleWithSuggestions = people.filter((p) => p.suggestion_count > 0);
  const peopleWithSuggestionsCount = peopleWithSuggestions.length;
  const peopleSuggestionSum = peopleWithSuggestions.reduce(
    (acc, p) => acc + p.suggestion_count,
    0,
  );
  const totalPendingSuggestions =
    peopleSuggestionSum > 0 ? peopleSuggestionSum : (overview?.stats.suggested_faces ?? 0);
  const trimmedPeopleQuery = peopleSearchQuery.trim().toLowerCase();
  const filteredPeople = trimmedPeopleQuery
    ? people.filter((p) => p.name.toLowerCase().includes(trimmedPeopleQuery))
    : people;
  const clusters = overview?.clusters ?? [];
  const validSelectedClusterIds = selectedClusterIds.filter((id) =>
    clusters.some((c) => c.id === id),
  );
  const canUndo = Boolean(overview?.latest_undo_batch_uuid);
  const hiddenClusterCount = showHiddenGroups
    ? Math.max(hiddenTotalCount, getIgnoredClusterCount(overview))
    : getIgnoredClusterCount(overview);
  const hasMoreHiddenClusters = hiddenClusters.length < hiddenTotalCount;
  const remainingHiddenClusters = Math.max(0, hiddenTotalCount - hiddenClusters.length);
  const visibleClusters = clusters.slice(0, visibleClusterCount);
  const hasMoreClusters = visibleClusterCount < clusters.length;
  const remainingClusters = Math.max(0, clusters.length - visibleClusters.length);

  const handleLoadMoreClusters = useCallback(() => {
    setVisibleClusterCount((prev) => Math.min(clusters.length, prev + UNNAMED_GROUPS_PAGE_SIZE));
  }, [clusters.length]);

  useEffect(() => {
    setVisibleClusterCount(UNNAMED_GROUPS_PAGE_SIZE);
    setSelectedClusterIds([]);
    lastSelectedClusterIdRef.current = null;
    setConfirmApproveAllSuggestions(false);
  }, [entityFilter]);

  useEffect(() => {
    if (
      selectedPersonId === null ||
      detailTab !== 'photos' ||
      !personAssetsNextCursor ||
      loadingMorePersonAssets
    ) {
      return;
    }
    if (typeof IntersectionObserver === 'undefined') return;
    const sentinel = personAssetsSentinelRef.current;
    if (!sentinel) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void handleLoadMorePersonAssets();
        }
      },
      {
        root: personDetailScrollRef.current,
        rootMargin: '250px',
      },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [
    selectedPersonId,
    detailTab,
    personAssetsNextCursor,
    loadingMorePersonAssets,
    handleLoadMorePersonAssets,
  ]);

  useEffect(() => {
    if (selectedPersonId !== null || !hasMoreClusters) return;
    if (typeof IntersectionObserver === 'undefined') return;
    const sentinel = loadMoreSentinelRef.current;
    if (!sentinel) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisibleClusterCount((prev) =>
            Math.min(clusters.length, prev + UNNAMED_GROUPS_PAGE_SIZE),
          );
        }
      },
      {
        root: overviewScrollRef.current,
        rootMargin: '250px',
      },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [selectedPersonId, hasMoreClusters, clusters.length, visibleClusterCount]);

  // ============================================================================
  // PERSON DETAIL SUB-VIEW
  // ============================================================================
  if (selectedPersonId !== null) {
    return (
      <div
        className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
        data-testid="person-detail-view"
      >
        {/* Detail Header */}
        <header className="shrink-0 px-4 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/75 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => {
                setSelectedPersonId(null);
                onClearInitialPerson?.();
              }}
              className="flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>People</span>
            </button>

            {personDetail?.cover_crop_url ? (
              <img
                src={personDetail.cover_crop_url}
                alt={personDetail.name}
                decoding="async"
                className="w-9 h-9 rounded-full object-cover border border-[var(--mm-border)] shrink-0"
              />
            ) : (
              <div className="w-9 h-9 rounded-full bg-[var(--mm-bg)] border border-[var(--mm-border)] flex items-center justify-center shrink-0">
                <Users className="w-4 h-4 text-[var(--mm-fg-muted)]" />
              </div>
            )}

            {editingName ? (
              <form onSubmit={(e) => void handleRenamePerson(e)} className="flex items-center gap-1.5">
                <input
                  type="text"
                  value={renameDraft}
                  onChange={(e) => setRenameDraft(e.target.value)}
                  aria-label="Rename person"
                  className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
                <button
                  type="submit"
                  disabled={busy === 'rename'}
                  className="px-2 py-1 text-xs bg-[var(--mm-accent)] text-[#11121a] font-medium mm-radius"
                >
                  Save
                </button>
                <button
                  type="button"
                  onClick={() => setEditingName(false)}
                  className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </form>
            ) : (
              <div className="flex items-center gap-2 min-w-0">
                <h1 className="text-sm font-semibold truncate">
                  {personDetail?.name ?? 'Loading…'}
                </h1>
                {personDetail?.entity_type === 'pet' && (
                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] shrink-0">
                    <PawPrint className="w-2.5 h-2.5" />
                    <span>Pet</span>
                  </span>
                )}
                {personDetail && (
                  <>
                    <button
                      type="button"
                      data-testid="person-detail-favorite-btn"
                      aria-label={
                        personDetail.is_favorite
                          ? `Unpin ${personDetail.name} from favorites`
                          : `Pin ${personDetail.name} to favorites`
                      }
                      aria-pressed={Boolean(personDetail.is_favorite)}
                      title={
                        personDetail.is_favorite
                          ? 'Pinned favorite (click to unpin)'
                          : 'Pin to top of People'
                      }
                      onClick={() => void handleToggleFavorite(personDetail)}
                      className={`p-1 rounded transition-colors ${
                        personDetail.is_favorite
                          ? 'text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/15'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-warning)] hover:bg-[var(--mm-bg)]'
                      }`}
                    >
                      <Star
                        className={`w-3.5 h-3.5 ${
                          personDetail.is_favorite ? 'fill-[var(--mm-warning)]' : ''
                        }`}
                      />
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setRenameDraft(personDetail.name);
                        setEditingName(true);
                      }}
                      aria-label="Edit person name"
                      className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      <Pencil className="w-3 h-3" />
                    </button>
                  </>
                )}
              </div>
            )}

            {personDetail && (
              <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)] shrink-0">
                {personDetail.asset_count} photos · {personDetail.face_count} faces
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <div className="flex items-center gap-1">
              {(['photos', 'faces'] as const).map((tab) => (
                <button
                  key={tab}
                  type="button"
                  role="tab"
                  aria-selected={detailTab === tab}
                  onClick={() => setDetailTab(tab)}
                  className={`px-2.5 py-1 text-xs capitalize border mm-radius ${
                    detailTab === tab
                      ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                      : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  {tab}
                </button>
              ))}
            </div>

            {canUndo && (
              <button
                type="button"
                disabled={busy === 'undo'}
                onClick={() => void handleUndo()}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
                title="Undo last face action (Ctrl+Z)"
              >
                <Undo2 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Undo</span>
              </button>
            )}
          </div>
        </header>

        {toast && (
          <div
            className={`shrink-0 px-4 py-1.5 text-xs border-b flex items-center justify-between ${
              toast.tone === 'error'
                ? 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
                : 'border-[var(--mm-accent)]/30 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)]'
            }`}
          >
            <span>{toast.text}</span>
            <button type="button" onClick={() => setToast(null)}>
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        <div ref={personDetailScrollRef} className="flex-1 overflow-y-auto p-4 space-y-5">
          {loadingDetail && !personDetail ? (
            <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
              Loading person details…
            </div>
          ) : (
            <>
              {/* Review Suggestions Multi-Row Grid with Batch Selection & Actions */}
              {personDetail && personDetail.suggestions.length > 0 && (() => {
                const totalSuggestions = personDetail.suggestions.length;
                const visibleSuggestions = showAllSuggestions
                  ? personDetail.suggestions
                  : personDetail.suggestions.slice(0, SUGGESTIONS_INITIAL_VISIBLE);
                const hiddenSuggestionCount = Math.max(
                  0,
                  totalSuggestions - visibleSuggestions.length,
                );
                const validSelectedIds = selectedSuggestionIds.filter((id) =>
                  personDetail.suggestions.some((f) => f.id === id),
                );
                const selectedCount = validSelectedIds.length;
                const allSelected = selectedCount === totalSuggestions && totalSuggestions > 0;

                return (
                  <section
                    data-testid="suggestions-ribbon"
                    className="border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/8 p-3.5 mm-radius space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 flex-wrap">
                        <Sparkles className="w-4 h-4 text-[var(--mm-warning)]" />
                        <h2 className="text-xs font-semibold">
                          Review Suggestions ({totalSuggestions})
                        </h2>
                        {selectedCount > 0 && (
                          <span
                            data-testid="suggestions-selected-count"
                            className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                          >
                            {selectedCount} selected
                          </span>
                        )}
                        {hiddenSuggestionCount > 0 && (
                          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                            Showing {visibleSuggestions.length} of {totalSuggestions}
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        {!allSelected && (
                          <button
                            type="button"
                            data-testid="suggestions-select-all-btn"
                            disabled={busy !== null}
                            onClick={handleSelectAllSuggestions}
                            className="px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                          >
                            Select All
                          </button>
                        )}

                        {selectedCount > 0 && (
                          <>
                            <button
                              type="button"
                              data-testid="confirm-selected-suggestions-btn"
                              disabled={busy !== null}
                              onClick={() => void handleConfirmSelectedSuggestions()}
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
                            >
                              <Check className="w-3.5 h-3.5" />
                              <span>Confirm Selected ({selectedCount})</span>
                            </button>
                            <button
                              type="button"
                              data-testid="reject-selected-suggestions-btn"
                              disabled={busy !== null}
                              onClick={() => void handleRejectSelectedSuggestions()}
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius disabled:opacity-50"
                            >
                              <X className="w-3.5 h-3.5" />
                              <span>Reject Selected ({selectedCount})</span>
                            </button>
                            <button
                              type="button"
                              data-testid="suggestions-clear-selection-btn"
                              disabled={busy !== null}
                              onClick={handleClearSuggestionSelection}
                              className="px-2 py-1 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                            >
                              Clear
                            </button>
                          </>
                        )}

                        <button
                          type="button"
                          data-testid="confirm-all-suggestions-btn"
                          disabled={busy !== null}
                          onClick={() => void handleConfirmAllSuggestions()}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
                        >
                          <CheckCheck className="w-3.5 h-3.5" />
                          <span>Confirm All ({totalSuggestions})</span>
                        </button>

                        <button
                          type="button"
                          data-testid="reject-all-suggestions-btn"
                          disabled={busy !== null}
                          onClick={() => void handleRejectAllSuggestions()}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-danger)]/50 bg-[var(--mm-bg)] text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 mm-radius disabled:opacity-50"
                        >
                          <X className="w-3.5 h-3.5" />
                          <span>Reject All ({totalSuggestions})</span>
                        </button>
                      </div>
                    </div>

                    <div
                      data-testid="suggestions-grid"
                      className="grid grid-cols-3 sm:grid-cols-5 md:grid-cols-6 lg:grid-cols-8 xl:grid-cols-10 gap-2.5"
                    >
                      {visibleSuggestions.map((face, faceIdx) => {
                        const isSelected = selectedSuggestionIds.includes(face.id);
                        return (
                          <div
                            key={face.id}
                            data-testid={`suggestion-face-${face.id}`}
                            className={`border bg-[var(--mm-bg-elevated)] mm-radius overflow-hidden transition-colors ${
                              isSelected
                                ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70'
                                : 'border-[var(--mm-border)]'
                            }`}
                          >
                            <div className="relative aspect-square bg-[var(--mm-bg)]">
                              <button
                                type="button"
                                data-testid={`suggestion-face-thumb-${face.id}`}
                                onClick={() =>
                                  openFaceContext(
                                    personDetail.suggestions,
                                    faceIdx,
                                    `${personDetail.name} · Suggestions`,
                                  )
                                }
                                title="Click to view full photo in context"
                                aria-label={`View photo in context for suggested face ${face.id}`}
                                className="relative block w-full h-full bg-[var(--mm-bg)] cursor-pointer overflow-hidden hover:ring-2 hover:ring-inset hover:ring-[var(--mm-accent)] focus:outline-none focus:ring-2 focus:ring-inset focus:ring-[var(--mm-accent)] transition group"
                              >
                                {face.crop_url ? (
                                  <img
                                    src={face.crop_url}
                                    alt={`Suggested face ${face.id}`}
                                    loading="lazy"
                                    decoding="async"
                                    className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                                  />
                                ) : (
                                  <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                    Face #{face.id}
                                  </div>
                                )}
                                {face.suggestion_confidence !== null && (
                                  <span className="pointer-events-none absolute bottom-1 right-1 px-1 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-[var(--mm-warning)] rounded">
                                    {Math.round(face.suggestion_confidence * 100)}%
                                  </span>
                                )}
                              </button>

                              <label
                                onClick={(e) => e.stopPropagation()}
                                title="Select suggestion (Shift+click for range)"
                                className="absolute top-1.5 left-1.5 z-10 flex items-center justify-center p-0.5 rounded bg-black/55 backdrop-blur-[1px] cursor-pointer"
                              >
                                <input
                                  type="checkbox"
                                  data-testid={`suggestion-checkbox-${face.id}`}
                                  aria-label={`Select suggestion ${face.id}`}
                                  checked={isSelected}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleToggleSuggestionSelect(face.id, e.shiftKey);
                                  }}
                                  onChange={() => {}}
                                  className="w-4 h-4 accent-[var(--mm-accent)] cursor-pointer"
                                />
                              </label>
                            </div>
                            <div className="grid grid-cols-2 divide-x divide-[var(--mm-border)] border-t border-[var(--mm-border)]">
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => void handleConfirmSuggestion(face.id)}
                                aria-label={`Confirm suggestion ${face.id}`}
                                title="Confirm"
                                className="py-1.5 flex items-center justify-center text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15"
                              >
                                <Check className="w-3.5 h-3.5" />
                              </button>
                              <button
                                type="button"
                                disabled={busy !== null}
                                onClick={() => void handleRejectFace(face.id)}
                                aria-label={`Not This Person ${face.id}`}
                                title="Not This Person (won't suggest again)"
                                className="py-1.5 flex items-center justify-center text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15"
                              >
                                <X className="w-3.5 h-3.5" />
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    {hiddenSuggestionCount > 0 && (
                      <div className="flex justify-center pt-1">
                        <button
                          type="button"
                          data-testid="suggestions-show-all-btn"
                          onClick={() => setShowAllSuggestions(true)}
                          className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors"
                        >
                          Show All ({totalSuggestions})
                        </button>
                      </div>
                    )}
                  </section>
                );
              })()}

              {/* Sub-tab 1: Photos */}
              {detailTab === 'photos' && (
                <section className="space-y-3" data-testid="person-photos-tab">
                  {personAssets.length === 0 ? (
                    <div className="text-center py-10 text-xs text-[var(--mm-fg-muted)]">
                      No photos linked to this person yet.
                    </div>
                  ) : (
                    <>
                      {personAssetsTotalCount > personAssets.length && (
                        <div className="flex items-center justify-end">
                          <span
                            data-testid="person-assets-progress"
                            className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                          >
                            Showing {personAssets.length.toLocaleString()} of{' '}
                            {personAssetsTotalCount.toLocaleString()} photos
                          </span>
                        </div>
                      )}
                      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
                        {personAssets.map((asset, idx) => (
                          <button
                            key={asset.id}
                            type="button"
                            onClick={() => onOpenLoupeWithAssets(personAssets, idx)}
                            className="relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] cursor-pointer text-left"
                          >
                            {asset.grid_url || asset.micro_url ? (
                              <img
                                src={asset.grid_url || asset.micro_url || ''}
                                alt={asset.filename}
                                loading="lazy"
                                decoding="async"
                                className="w-full h-full object-cover"
                              />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] px-1">
                                {asset.filename}
                              </div>
                            )}
                            {asset.rating > 0 && (
                              <StarRatingBadge
                                rating={asset.rating}
                                testId={`person-tile-stars-${asset.id}`}
                                className="absolute bottom-1.5 right-1.5 z-10"
                              />
                            )}
                          </button>
                        ))}
                      </div>

                      {personAssetsNextCursor !== null && (
                        <div
                          ref={personAssetsSentinelRef}
                          data-testid="person-assets-sentinel"
                          className="flex flex-col items-center justify-center gap-2 pt-3 pb-4"
                        >
                          <button
                            type="button"
                            data-testid="load-more-person-assets-btn"
                            disabled={loadingMorePersonAssets}
                            onClick={() => void handleLoadMorePersonAssets()}
                            className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
                          >
                            {loadingMorePersonAssets
                              ? 'Loading more photos…'
                              : personAssetsTotalCount > personAssets.length
                                ? `Load More Photos (${(personAssetsTotalCount - personAssets.length).toLocaleString()} remaining)`
                                : 'Load More Photos'}
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </section>
              )}

              {/* Sub-tab 2: Faces (Split, Pin Exemplar, Set Cover, Reject, Ignore) */}
              {detailTab === 'faces' && personDetail && (
                <section className="space-y-3" data-testid="person-faces-tab">
                  {/* Split Faces Bar */}
                  {selectedFaceIds.length > 0 && (
                    <form
                      onSubmit={(e) => void handleSplitSelectedFaces(e)}
                      className="flex flex-wrap items-center gap-2 p-3 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 mm-radius text-xs"
                    >
                      <Scissors className="w-4 h-4 text-[var(--mm-accent)]" />
                      <span className="font-medium">
                        {selectedFaceIds.length} face{selectedFaceIds.length === 1 ? '' : 's'} selected
                      </span>
                      <input
                        type="text"
                        value={splitNameDraft}
                        onChange={(e) => setSplitNameDraft(e.target.value)}
                        placeholder="New person name (optional)…"
                        aria-label="Split new person name"
                        className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                      />
                      <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={splitAddNegative}
                          onChange={(e) => setSplitAddNegative(e.target.checked)}
                          className="accent-[var(--mm-accent)]"
                        />
                        <span>Don&apos;t auto-match to this person again</span>
                      </label>
                      <button
                        type="submit"
                        disabled={busy === 'split'}
                        className="px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
                      >
                        Split into New Person
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedFaceIds([]);
                          lastSelectedFaceIdRef.current = null;
                        }}
                        className="px-2 py-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        Cancel
                      </button>
                    </form>
                  )}

                  <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 gap-3">
                    {personDetail.recent_faces.map((face, faceIdx) => {
                      const checked = selectedFaceIds.includes(face.id);
                      const isCover = personDetail.cover_face_id === face.id;
                      return (
                        <div
                          key={face.id}
                          data-testid={`person-face-card-${face.id}`}
                          className={`border mm-radius overflow-hidden bg-[var(--mm-bg-elevated)]/80 ${
                            checked ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]' : 'border-[var(--mm-border)]'
                          }`}
                        >
                          <div className="relative aspect-square bg-[var(--mm-bg)]">
                            <button
                              type="button"
                              data-testid={`person-face-thumb-${face.id}`}
                              onClick={() =>
                                openFaceContext(
                                  personDetail.recent_faces,
                                  faceIdx,
                                  personDetail.name,
                                )
                              }
                              title="Click to view full photo in context"
                              aria-label={`View photo in context for face ${face.id}`}
                              className="block w-full h-full cursor-pointer overflow-hidden hover:ring-2 hover:ring-inset hover:ring-[var(--mm-accent)] focus:outline-none focus:ring-2 focus:ring-inset focus:ring-[var(--mm-accent)] transition group"
                            >
                              {face.crop_url ? (
                                <img
                                  src={face.crop_url}
                                  alt={`Face ${face.id}`}
                                  loading="lazy"
                                  decoding="async"
                                  className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                                />
                              ) : (
                                <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                  Face #{face.id}
                                </div>
                              )}
                            </button>

                            <input
                              type="checkbox"
                              data-testid={`face-split-checkbox-${face.id}`}
                              aria-label={`Select face ${face.id} for split`}
                              title="Select face for split (Shift+click for range)"
                              checked={checked}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleToggleFaceSelect(face.id, e.shiftKey);
                              }}
                              onChange={() => {}}
                              className="absolute top-1.5 left-1.5 z-10 w-4 h-4 accent-[var(--mm-accent)] cursor-pointer"
                            />

                            {(face.is_exemplar || isCover) && (
                              <span className="pointer-events-none absolute top-1.5 right-1.5 px-1.5 py-0.5 text-[9px] font-mono-tabular bg-black/75 text-[var(--mm-accent)] rounded">
                                {isCover ? 'COVER' : 'REFERENCE'}
                              </span>
                            )}
                          </div>

                          <div className="p-1.5 flex items-center justify-between gap-1 border-t border-[var(--mm-border)]/70">
                            <button
                              type="button"
                              onClick={() => void handlePinExemplar(face.id, false)}
                              title="Pin as Reference Face (helps recognize across ages)"
                              aria-label={`Pin Reference Face ${face.id}`}
                              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)]"
                            >
                              <Pin className="w-3.5 h-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={() => void handlePinExemplar(face.id, true)}
                              title="Set as Cover Photo"
                              aria-label={`Set Cover ${face.id}`}
                              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-warning)]"
                            >
                              <ImageIcon className="w-3.5 h-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleRejectFace(face.id)}
                              title="Not This Person"
                              aria-label={`Not This Person face ${face.id}`}
                              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleIgnoreFace(face.id)}
                              title="Not a Face"
                              aria-label={`Not a Face ${face.id}`}
                              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                            >
                              <EyeOff className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>
              )}
            </>
          )}
        </div>

        <FaceContextModal
          open={contextModal !== null}
          faces={contextModal?.faces ?? []}
          initialIndex={contextModal?.initialIndex ?? 0}
          groupLabel={contextModal?.groupLabel ?? ''}
          onClose={closeFaceContext}
          onOpenInLoupe={handleOpenContextAssetInLoupe}
        />
      </div>
    );
  }

  // ============================================================================
  // PEOPLE OVERVIEW (NAMED PEOPLE + UNNAMED CLUSTERS)
  // ============================================================================
  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="people-view"
    >
      {/* Top Bar */}
      <header className="shrink-0 min-h-11 px-4 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0 flex-wrap">
          <div className="flex items-center gap-1.5">
            <Users className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">People &amp; Pets</h1>
          </div>

          <div
            role="group"
            aria-label="Filter people and pets"
            className="flex items-center gap-1 p-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
          >
            {(
              [
                { id: 'all', label: 'All' },
                { id: 'person', label: 'People' },
                { id: 'pet', label: 'Pets' },
              ] as const
            ).map((tab) => {
              const active = entityFilter === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  data-testid={`people-filter-${tab.id}`}
                  aria-pressed={active}
                  onClick={() => {
                    setSelectedPersonIds([]);
                    setMergeTargetId(null);
                    setEntityFilter(tab.id);
                  }}
                  className={`inline-flex items-center gap-1 px-2.5 py-0.5 text-[11px] font-medium rounded transition-colors ${
                    active
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  {tab.id === 'pet' && <PawPrint className="w-3 h-3" />}
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          {overview?.stats && (
            <div className="hidden sm:flex items-center gap-1.5 font-mono-tabular text-[11px]">
              <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] rounded text-[var(--mm-fg)]">
                {overview.stats.named_people} Named
              </span>
              <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] rounded text-[var(--mm-fg-muted)]">
                {overview.stats.unnamed_clusters} Unnamed Groups
              </span>
              {overview.stats.suggested_faces > 0 && (
                <span className="px-2 py-0.5 border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 rounded text-[var(--mm-warning)]">
                  {overview.stats.suggested_faces} Suggestions
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0 flex-wrap">
          {totalPendingSuggestions > 0 && (
            <button
              type="button"
              data-testid="approve-all-suggestions-btn"
              disabled={busy !== null}
              aria-expanded={confirmApproveAllSuggestions}
              onClick={() => setConfirmApproveAllSuggestions((v) => !v)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-[var(--mm-success)]/55 bg-[var(--mm-success)]/14 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/22 mm-radius transition-colors disabled:opacity-50"
              title={`Approve all ${totalPendingSuggestions.toLocaleString()} pending face suggestions`}
            >
              <CheckCheck className="w-3.5 h-3.5" />
              <span>
                {busy === 'confirm-all-global'
                  ? 'Approving…'
                  : `Approve All Suggestions (${totalPendingSuggestions.toLocaleString()})`}
              </span>
            </button>
          )}

          {canUndo && (
            <button
              type="button"
              disabled={busy === 'undo'}
              onClick={() => void handleUndo()}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius"
              title="Undo last People/Face action (Ctrl+Z)"
            >
              <Undo2 className="w-3.5 h-3.5" />
              <span>Undo (Ctrl+Z)</span>
            </button>
          )}

          <button
            type="button"
            data-testid="toggle-hidden-groups-btn"
            aria-pressed={showHiddenGroups}
            onClick={() => setShowHiddenGroups((v) => !v)}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border mm-radius transition-colors ${
              showHiddenGroups
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
            title={showHiddenGroups ? 'Close hidden face groups' : 'View hidden face groups'}
          >
            {showHiddenGroups ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            <span>Hidden Groups</span>
            <span
              data-testid="hidden-groups-count"
              className={`px-1.5 py-0.5 text-[10px] leading-none font-mono-tabular rounded-full ${
                showHiddenGroups
                  ? 'bg-[var(--mm-accent)]/25 text-[var(--mm-accent)]'
                  : 'bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] border border-[var(--mm-border)]'
              }`}
            >
              {hiddenClusterCount.toLocaleString()}
            </span>
          </button>

          <button
            type="button"
            disabled={busy === 'recluster'}
            onClick={() => void handleRecluster()}
            className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busy === 'recluster' ? 'animate-spin' : ''}`} />
            <span>Group Faces</span>
          </button>
        </div>
      </header>

      {/* Inline Confirmation for Approve All Suggestions */}
      {confirmApproveAllSuggestions && totalPendingSuggestions > 0 && (() => {
        const hasPetSuggestions = peopleWithSuggestions.some((p) => p.entity_type === 'pet');
        const hasPersonSuggestions = peopleWithSuggestions.some(
          (p) => (p.entity_type ?? 'person') === 'person',
        );
        const scopeNoun =
          entityFilter === 'pet' || (hasPetSuggestions && !hasPersonSuggestions)
            ? peopleWithSuggestionsCount === 1
              ? 'pet'
              : 'pets'
            : hasPetSuggestions && hasPersonSuggestions
              ? 'people & pets'
              : peopleWithSuggestionsCount === 1
                ? 'person'
                : 'people';

        return (
          <div
            data-testid="approve-all-suggestions-confirm"
            className="shrink-0 px-4 py-2.5 border-b border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-xs flex flex-wrap items-center justify-between gap-3"
          >
            <div className="space-y-0.5 text-[var(--mm-fg)]">
              <div className="font-semibold text-[var(--mm-warning)]">
                Approve all {totalPendingSuggestions.toLocaleString()} pending{' '}
                {entityFilter === 'pet' ? 'pet ' : 'face '}
                suggestion{totalPendingSuggestions === 1 ? '' : 's'}
                {peopleWithSuggestionsCount > 0
                  ? ` across ${peopleWithSuggestionsCount.toLocaleString()} ${scopeNoun}`
                  : ''}
                ?
              </div>
              <div className="text-[11px] text-[var(--mm-fg-muted)]">
                Confirms every pending suggestion in one atomic batch and updates recognition
                prototypes &amp; search. Press Ctrl+Z anytime to undo the entire batch.
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                data-testid="cancel-approve-all-suggestions-btn"
                disabled={busy !== null}
                onClick={() => setConfirmApproveAllSuggestions(false)}
                className="px-2.5 py-1 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="confirm-approve-all-suggestions-btn"
                disabled={busy !== null}
                onClick={() => void handleConfirmAllGlobalSuggestions()}
                className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
              >
                <CheckCheck className="w-3.5 h-3.5" />
                <span>Approve All ({totalPendingSuggestions.toLocaleString()})</span>
              </button>
            </div>
          </div>
        );
      })()}

      {/* Toast Banner */}
      {toast && (
        <div
          data-testid="people-toast"
          className={`shrink-0 px-4 py-2 text-xs border-b flex items-center justify-between ${
            toast.tone === 'error'
              ? 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
              : 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
          }`}
        >
          <span>{toast.text}</span>
          <button type="button" onClick={() => setToast(null)}>
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Merge Selected Sticky Bar */}
      {selectedPersonIds.length >= 2 && (
        <div
          data-testid="merge-selected-bar"
          className="shrink-0 px-4 py-2 border-b border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex flex-wrap items-center justify-between gap-2 text-xs"
        >
          <div className="flex items-center gap-2">
            <GitMerge className="w-4 h-4 text-[var(--mm-accent)]" />
            <span className="font-medium">{selectedPersonIds.length} people selected</span>
            <span className="text-[var(--mm-fg-muted)]">Keep name:</span>
            <select
              aria-label="Merge target person"
              value={mergeTargetId ?? selectedPersonIds[0] ?? ''}
              onChange={(e) => setMergeTargetId(Number(e.target.value))}
              className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              {selectedPersonIds.map((id) => {
                const p = people.find((x) => x.id === id);
                return (
                  <option key={id} value={id}>
                    {p?.name ?? `Person #${id}`}
                  </option>
                );
              })}
            </select>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setSelectedPersonIds([]);
                setMergeTargetId(null);
              }}
              className="px-2.5 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius text-[var(--mm-fg-muted)]"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={busy === 'merge'}
              onClick={() => void handleMergeSelected()}
              className="px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
            >
              Merge Selected
            </button>
          </div>
        </div>
      )}

      <div ref={overviewScrollRef} className="flex-1 overflow-y-auto p-4 space-y-6">
        {loading && !overview ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading people &amp; face groups…
          </div>
        ) : (
          <>
            {/* Hidden Face Groups Panel (toggled from header button) */}
            {showHiddenGroups && (
              <section
                data-testid="hidden-groups-section"
                className="space-y-3 p-4 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/45 mm-radius"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <EyeOff className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
                    <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      Hidden Face Groups ({hiddenTotalCount.toLocaleString()})
                    </h2>
                  </div>
                  <div className="flex items-center gap-2">
                    {hiddenTotalCount > HIDDEN_GROUPS_PAGE_SIZE && (
                      <span
                        data-testid="hidden-groups-progress"
                        className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                      >
                        Showing {hiddenClusters.length.toLocaleString()} of{' '}
                        {hiddenTotalCount.toLocaleString()}
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={() => setShowHiddenGroups(false)}
                      aria-label="Close hidden face groups"
                      className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                {loadingHidden && hiddenClusters.length === 0 ? (
                  <div className="py-6 text-center text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
                    Loading hidden face groups…
                  </div>
                ) : hiddenClusters.length === 0 ? (
                  <div className="p-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius text-xs text-[var(--mm-fg-muted)]">
                    No hidden face groups. Groups you hide from Unnamed Face Groups appear here so you can restore or name them anytime.
                  </div>
                ) : (
                  <>
                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
                      {hiddenClusters.map((cluster) => (
                        <div
                          key={cluster.id}
                          data-testid={`hidden-cluster-card-${cluster.id}`}
                          className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/75 p-3.5 mm-radius space-y-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 text-xs flex-wrap">
                              <span className="font-semibold">Group #{cluster.id}</span>
                              <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]">
                                Hidden
                              </span>
                              {cluster.entity_type === 'pet' && (
                                <span
                                  data-testid={`pet-badge-hidden-cluster-${cluster.id}`}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                                >
                                  <PawPrint className="w-2.5 h-2.5" />
                                  <span>Pet</span>
                                </span>
                              )}
                              <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                                {cluster.face_count} {cluster.entity_type === 'pet' ? 'photos' : 'faces'}
                              </span>
                              {renderMaybeSuggestionPill(cluster, { fromHidden: true })}
                            </div>
                            <button
                              type="button"
                              disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                              data-testid={`restore-cluster-${cluster.id}`}
                              aria-label={`Restore group ${cluster.id}`}
                              onClick={() => void handleRestoreCluster(cluster)}
                              className="inline-flex items-center gap-1 px-2.5 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
                            >
                              <RotateCcw className="w-3 h-3" />
                              <span>Restore</span>
                            </button>
                          </div>

                          {/* Sample Face Strip */}
                          <div className="flex items-center gap-2 overflow-x-auto py-1 px-0.5">
                            {cluster.sample_faces.map((face, faceIdx) => (
                              <button
                                key={face.id}
                                type="button"
                                data-testid={`hidden-cluster-face-thumb-${cluster.id}-${face.id}`}
                                onClick={() =>
                                  openFaceContext(
                                    cluster.sample_faces,
                                    faceIdx,
                                    `Hidden Group #${cluster.id}`,
                                  )
                                }
                                title="Click to view full photo in context"
                                aria-label={`View photo in context for hidden group ${cluster.id} face ${faceIdx + 1} of ${cluster.sample_faces.length}`}
                                className="w-16 h-16 shrink-0 rounded-full overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] cursor-pointer hover:ring-2 hover:ring-[var(--mm-accent)] hover:scale-105 focus:outline-none focus:ring-2 focus:ring-[var(--mm-accent)] transition"
                              >
                                {face.crop_url ? (
                                  <img
                                    src={face.crop_url}
                                    alt={`Hidden cluster ${cluster.id} face ${face.id}`}
                                    loading="lazy"
                                    decoding="async"
                                    className="w-full h-full object-cover"
                                  />
                                ) : (
                                  <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                    #{face.id}
                                  </div>
                                )}
                              </button>
                            ))}
                          </div>

                          {/* Inline Name New or Assign Existing right from Hidden Groups */}
                          <div className="flex flex-wrap items-center gap-2 text-xs">
                            <form
                              onSubmit={(e) => {
                                e.preventDefault();
                                void handleNameCluster(cluster, { fromHidden: true });
                              }}
                              className="flex items-center gap-1.5 flex-1 min-w-[220px]"
                            >
                              <select
                                aria-label={`Type for hidden cluster ${cluster.id}`}
                                value={clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'}
                                onChange={(e) =>
                                  setClusterEntityDrafts((prev) => ({
                                    ...prev,
                                    [cluster.id]: e.target.value as EntityType,
                                  }))
                                }
                                className="h-7 px-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px]"
                              >
                                <option value="person">Person</option>
                                <option value="pet">Pet</option>
                              </select>
                              <input
                                type="text"
                                value={clusterNameDrafts[cluster.id] ?? ''}
                                onChange={(e) =>
                                  setClusterNameDrafts((prev) => ({
                                    ...prev,
                                    [cluster.id]: e.target.value,
                                  }))
                                }
                                placeholder={
                                  (clusterEntityDrafts[cluster.id] ?? cluster.entity_type) === 'pet'
                                    ? 'Name as pet…'
                                    : 'Name as new person…'
                                }
                                aria-label={`Name hidden cluster ${cluster.id}`}
                                className="flex-1 h-7 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                              />
                              <button
                                type="submit"
                                disabled={
                                  !(clusterNameDrafts[cluster.id] ?? '').trim() ||
                                  busy !== null ||
                                  pendingClusterIds.includes(cluster.id)
                                }
                                className="inline-flex items-center gap-1 h-7 px-2.5 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
                              >
                                <UserPlus className="w-3 h-3" />
                                <span>Name</span>
                              </button>
                            </form>

                            {people.some((p) => p.id > 0) && (
                              <div className="flex items-center gap-1.5">
                                <SearchablePersonPicker
                                  people={people}
                                  value={clusterAssignDrafts[cluster.id] ?? ''}
                                  ariaLabel={`Assign hidden cluster ${cluster.id} to existing person`}
                                  disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                                  onChange={(nextVal) =>
                                    setClusterAssignDrafts((prev) => ({
                                      ...prev,
                                      [cluster.id]: nextVal,
                                    }))
                                  }
                                  onSubmitSelected={(targetPersonId) =>
                                    void handleAssignClusterToExisting(cluster, {
                                      fromHidden: true,
                                      targetPersonId,
                                    })
                                  }
                                />
                                <button
                                  type="button"
                                  disabled={
                                    !clusterAssignDrafts[cluster.id] ||
                                    busy !== null ||
                                    pendingClusterIds.includes(cluster.id)
                                  }
                                  onClick={() =>
                                    void handleAssignClusterToExisting(cluster, {
                                      fromHidden: true,
                                    })
                                  }
                                  className="inline-flex items-center gap-1 h-7 px-2 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-40 mm-radius"
                                >
                                  <UserCheck className="w-3 h-3" />
                                  <span>Assign</span>
                                </button>
                              </div>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>

                    {hasMoreHiddenClusters && (
                      <div className="flex justify-center pt-2">
                        <button
                          type="button"
                          disabled={loadingMoreHidden}
                          data-testid="load-more-hidden-clusters-btn"
                          onClick={() =>
                            void loadHiddenClusters({
                              append: true,
                              offset: hiddenClusters.length,
                            })
                          }
                          className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
                        >
                          {loadingMoreHidden
                            ? 'Loading…'
                            : `Show More Hidden Groups (${Math.min(HIDDEN_GROUPS_PAGE_SIZE, remainingHiddenClusters)} of ${remainingHiddenClusters.toLocaleString()} remaining)`}
                        </button>
                      </div>
                    )}
                  </>
                )}
              </section>
            )}

            {/* Named People Grid */}
            <section className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  {entityFilter === 'pet'
                    ? trimmedPeopleQuery
                      ? `Named Pets (${filteredPeople.length} of ${people.length})`
                      : `Named Pets (${people.length})`
                    : entityFilter === 'person'
                      ? trimmedPeopleQuery
                        ? `Named People (${filteredPeople.length} of ${people.length})`
                        : `Named People (${people.length})`
                      : trimmedPeopleQuery
                        ? `Named People & Pets (${filteredPeople.length} of ${people.length})`
                        : `Named People & Pets (${people.length})`}
                </h2>
                <div className="flex items-center gap-3">
                  {people.length > 0 && (
                    <div className="relative flex items-center">
                      <Search className="pointer-events-none absolute left-2 w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
                      <input
                        type="search"
                        data-testid="people-search-input"
                        aria-label="Filter people"
                        value={peopleSearchQuery}
                        onChange={(e) => setPeopleSearchQuery(e.target.value)}
                        placeholder="Filter people…"
                        className="h-7 w-44 sm:w-52 pl-7 pr-6 text-xs bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                      />
                      {peopleSearchQuery && (
                        <button
                          type="button"
                          aria-label="Clear people filter"
                          onClick={() => setPeopleSearchQuery('')}
                          className="absolute right-1.5 p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      )}
                    </div>
                  )}
                  <span className="hidden sm:inline text-[11px] text-[var(--mm-fg-muted)]">
                    Select 2+ portraits to merge
                  </span>
                </div>
              </div>

              {people.length === 0 ? (
                <div className="p-5 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/40 mm-radius text-center text-xs text-[var(--mm-fg-muted)]">
                  No named people yet. Name a face group below or tag a face while viewing a photo (<kbd className="font-mono-tabular">f</kbd>).
                </div>
              ) : filteredPeople.length === 0 ? (
                <div
                  data-testid="people-search-empty"
                  className="p-5 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/40 mm-radius text-center text-xs text-[var(--mm-fg-muted)] space-y-2"
                >
                  <p>No people matching &ldquo;{peopleSearchQuery.trim()}&rdquo;.</p>
                  <button
                    type="button"
                    onClick={() => setPeopleSearchQuery('')}
                    className="px-2.5 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                  >
                    Clear filter
                  </button>
                </div>
              ) : (
                <div
                  data-testid="named-people-grid"
                  className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 xl:grid-cols-7 gap-4"
                >
                  {filteredPeople.map((person) => {
                    const selected = selectedPersonIds.includes(person.id);
                    const isSaving = savingPersonIds.includes(person.id);
                    const isPendingNew = person.id < 0;
                    return (
                      <div
                        key={person.id}
                        data-testid={`person-card-${person.id}`}
                        className={`group relative flex flex-col items-center p-3 border mm-radius bg-[var(--mm-bg-elevated)]/65 transition-colors ${
                          selected
                            ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]'
                            : isSaving
                              ? 'border-[var(--mm-accent)]/50'
                              : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60'
                        }`}
                      >
                        {!isPendingNew && (
                          <input
                            type="checkbox"
                            aria-label={`Select ${person.name} for merge`}
                            checked={selected}
                            onChange={() => toggleSelectPerson(person.id)}
                            className="absolute top-2 left-2 z-10 w-4 h-4 accent-[var(--mm-accent)] cursor-pointer"
                          />
                        )}

                        <div className="absolute top-2 right-2 z-10 flex items-center gap-1">
                          {isSaving ? (
                            <span
                              data-testid="person-saving-indicator"
                              title="Saving…"
                              className="px-1.5 py-0.5 text-[9px] font-mono-tabular font-medium rounded-full border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] animate-pulse"
                            >
                              Saving…
                            </span>
                          ) : (
                            person.suggestion_count > 0 && (
                              <span
                                title={`${person.suggestion_count} unreviewed suggestions`}
                                className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded-full bg-[var(--mm-warning)] text-[#11121a]"
                              >
                                +{person.suggestion_count}
                              </span>
                            )
                          )}
                          {!isPendingNew && (
                            <button
                              type="button"
                              data-testid={`person-favorite-btn-${person.id}`}
                              aria-label={
                                person.is_favorite
                                  ? `Unpin ${person.name} from favorites`
                                  : `Pin ${person.name} to favorites`
                              }
                              aria-pressed={Boolean(person.is_favorite)}
                              title={
                                person.is_favorite
                                  ? 'Pinned favorite (click to unpin)'
                                  : 'Pin to top of People'
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleToggleFavorite(person);
                              }}
                              className={`p-0.5 rounded transition-opacity ${
                                person.is_favorite
                                  ? 'opacity-100 text-[var(--mm-warning)]'
                                  : 'opacity-55 group-hover:opacity-100 focus:opacity-100 text-[var(--mm-fg-muted)] hover:text-[var(--mm-warning)]'
                              }`}
                            >
                              <Star
                                className={`w-3.5 h-3.5 ${
                                  person.is_favorite ? 'fill-[var(--mm-warning)]' : ''
                                }`}
                              />
                            </button>
                          )}
                        </div>

                        <button
                          type="button"
                          disabled={isPendingNew}
                          onClick={() => {
                            if (isPendingNew) return;
                            setSelectedPersonId(person.id);
                            setDetailTab('photos');
                          }}
                          className="flex flex-col items-center text-center w-full cursor-pointer disabled:cursor-wait"
                        >
                          <div className="relative w-28 h-28 sm:w-32 sm:h-32 rounded-full overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] mb-2.5">
                            {person.cover_crop_url ? (
                              <img
                                src={person.cover_crop_url}
                                alt={person.name}
                                loading="lazy"
                                decoding="async"
                                className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                              />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-[var(--mm-fg-muted)]">
                                {person.entity_type === 'pet' ? (
                                  <PawPrint className="w-8 h-8 opacity-40" />
                                ) : (
                                  <Users className="w-8 h-8 opacity-40" />
                                )}
                              </div>
                            )}
                          </div>
                          <div className="flex items-center justify-center gap-1 max-w-full">
                            <span className="text-xs font-semibold truncate">{person.name}</span>
                            {person.entity_type === 'pet' && (
                              <span
                                data-testid={`pet-badge-person-${person.id}`}
                                title="Pet"
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[9px] font-medium rounded-full border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] shrink-0"
                              >
                                <PawPrint className="w-2.5 h-2.5" />
                                <span>Pet</span>
                              </span>
                            )}
                          </div>
                          <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                            {person.asset_count.toLocaleString()} photos
                          </div>
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>

            {/* Unnamed Face Groups Section */}
            <section className="space-y-3 pt-4 border-t border-[var(--mm-border)]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Unnamed Face Groups ({clusters.length.toLocaleString()})
                  </h2>
                  {clusters.length > UNNAMED_GROUPS_PAGE_SIZE && (
                    <span
                      data-testid="unnamed-groups-progress"
                      className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                    >
                      Showing {visibleClusters.length.toLocaleString()} of{' '}
                      {clusters.length.toLocaleString()}
                    </span>
                  )}
                </div>

                {validSelectedClusterIds.length > 0 && (
                  <div
                    data-testid="batch-clusters-bar"
                    className="flex flex-wrap items-center gap-2 px-2.5 py-1 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 mm-radius text-xs"
                  >
                    <span className="font-medium font-mono-tabular">
                      {validSelectedClusterIds.length} selected
                    </span>
                    {validSelectedClusterIds.length < visibleClusters.length && (
                      <button
                        type="button"
                        data-testid="select-visible-clusters-btn"
                        disabled={busy !== null}
                        onClick={() => {
                          setSelectedClusterIds(visibleClusters.map((c) => c.id));
                          lastSelectedClusterIdRef.current =
                            visibleClusters[visibleClusters.length - 1]?.id ?? null;
                        }}
                        className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                      >
                        Select Visible ({visibleClusters.length})
                      </button>
                    )}
                    <button
                      type="button"
                      data-testid="hide-selected-clusters-btn"
                      disabled={busy !== null}
                      onClick={() => void handleBatchIgnoreClusters()}
                      className="inline-flex items-center gap-1 px-2.5 py-0.5 text-[11px] font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius disabled:opacity-50"
                    >
                      <EyeOff className="w-3 h-3" />
                      <span>Hide Selected Groups ({validSelectedClusterIds.length})</span>
                    </button>
                    <button
                      type="button"
                      data-testid="clear-cluster-selection-btn"
                      disabled={busy !== null}
                      onClick={() => {
                        setSelectedClusterIds([]);
                        lastSelectedClusterIdRef.current = null;
                      }}
                      className="px-1.5 py-0.5 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                    >
                      Clear
                    </button>
                  </div>
                )}
              </div>

              {clusters.length === 0 ? (
                <div className="p-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/30 mm-radius text-xs text-[var(--mm-fg-muted)]">
                  No unnamed face groups waiting for review.
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
                    {visibleClusters.map((cluster) => {
                      const isClusterSelected = selectedClusterIds.includes(cluster.id);
                      return (
                      <div
                        key={cluster.id}
                        data-testid={`cluster-card-${cluster.id}`}
                        className={`border bg-[var(--mm-bg-elevated)]/65 p-3.5 mm-radius space-y-3 transition-colors ${
                          isClusterSelected
                            ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)]'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 text-xs flex-wrap">
                            <input
                              type="checkbox"
                              data-testid={`select-cluster-checkbox-${cluster.id}`}
                              aria-label={`Select group ${cluster.id} for batch hide`}
                              title="Select group for batch hide (Shift+click for range)"
                              checked={isClusterSelected}
                              disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleToggleClusterSelect(cluster.id, e.shiftKey);
                              }}
                              onChange={() => {}}
                              className="w-3.5 h-3.5 accent-[var(--mm-accent)] cursor-pointer shrink-0"
                            />
                            <span className="font-semibold">Group #{cluster.id}</span>
                            {cluster.entity_type === 'pet' && (
                              <span
                                data-testid={`pet-badge-cluster-${cluster.id}`}
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                              >
                                <PawPrint className="w-2.5 h-2.5" />
                                <span>Pet</span>
                              </span>
                            )}
                            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                              {cluster.face_count} {cluster.entity_type === 'pet' ? 'photos' : 'faces'}
                            </span>
                            {renderMaybeSuggestionPill(cluster)}
                          </div>
                          <button
                            type="button"
                            disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                            onClick={() => void handleIgnoreCluster(cluster.id)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius"
                          >
                            <EyeOff className="w-3 h-3" />
                            <span>Ignore</span>
                          </button>
                        </div>

                        {/* Sample Face Strip */}
                        <div className="flex items-center gap-2 overflow-x-auto py-1 px-0.5">
                          {cluster.sample_faces.map((face, faceIdx) => (
                            <button
                              key={face.id}
                              type="button"
                              data-testid={`cluster-face-thumb-${cluster.id}-${face.id}`}
                              onClick={() =>
                                openFaceContext(
                                  cluster.sample_faces,
                                  faceIdx,
                                  `Group #${cluster.id}`,
                                )
                              }
                              title="Click to view full photo in context"
                              aria-label={`View photo in context for group ${cluster.id} face ${faceIdx + 1} of ${cluster.sample_faces.length}`}
                              className="w-16 h-16 shrink-0 rounded-full overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] cursor-pointer hover:ring-2 hover:ring-[var(--mm-accent)] hover:scale-105 focus:outline-none focus:ring-2 focus:ring-[var(--mm-accent)] transition"
                            >
                              {face.crop_url ? (
                                <img
                                  src={face.crop_url}
                                  alt={`Cluster ${cluster.id} face ${face.id}`}
                                  loading="lazy"
                                  decoding="async"
                                  className="w-full h-full object-cover"
                                />
                              ) : (
                                <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                                  #{face.id}
                                </div>
                              )}
                            </button>
                          ))}
                        </div>

                        {/* Name New or Assign Existing */}
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <form
                            onSubmit={(e) => {
                              e.preventDefault();
                              void handleNameCluster(cluster);
                            }}
                            className="flex items-center gap-1.5 flex-1 min-w-[220px]"
                          >
                            <select
                              aria-label={`Type for cluster ${cluster.id}`}
                              data-testid={`cluster-entity-type-${cluster.id}`}
                              value={clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'}
                              onChange={(e) =>
                                setClusterEntityDrafts((prev) => ({
                                  ...prev,
                                  [cluster.id]: e.target.value as EntityType,
                                }))
                              }
                              className="h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px]"
                            >
                              <option value="person">Person</option>
                              <option value="pet">Pet</option>
                            </select>
                            <input
                              type="text"
                              value={clusterNameDrafts[cluster.id] ?? ''}
                              onChange={(e) =>
                                setClusterNameDrafts((prev) => ({
                                  ...prev,
                                  [cluster.id]: e.target.value,
                                }))
                              }
                              placeholder={
                                (clusterEntityDrafts[cluster.id] ?? cluster.entity_type) === 'pet'
                                  ? 'Name as pet…'
                                  : 'Name as new person…'
                              }
                              aria-label={`Name cluster ${cluster.id}`}
                              className="flex-1 h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                            />
                            <button
                              type="submit"
                              disabled={
                                !(clusterNameDrafts[cluster.id] ?? '').trim() ||
                                busy !== null ||
                                pendingClusterIds.includes(cluster.id)
                              }
                              className="inline-flex items-center gap-1 h-7 px-2.5 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
                            >
                              <UserPlus className="w-3 h-3" />
                              <span>Name</span>
                            </button>
                          </form>

                          {people.some((p) => p.id > 0) && (
                            <div className="flex items-center gap-1.5">
                              <SearchablePersonPicker
                                people={people}
                                value={clusterAssignDrafts[cluster.id] ?? ''}
                                ariaLabel={`Assign cluster ${cluster.id} to existing person`}
                                disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                                onChange={(nextVal) =>
                                  setClusterAssignDrafts((prev) => ({
                                    ...prev,
                                    [cluster.id]: nextVal,
                                  }))
                                }
                                onSubmitSelected={(targetPersonId) =>
                                  void handleAssignClusterToExisting(cluster, { targetPersonId })
                                }
                              />
                              <button
                                type="button"
                                disabled={
                                  !clusterAssignDrafts[cluster.id] ||
                                  busy !== null ||
                                  pendingClusterIds.includes(cluster.id)
                                }
                                onClick={() => void handleAssignClusterToExisting(cluster)}
                                className="inline-flex items-center gap-1 h-7 px-2 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-40 mm-radius"
                              >
                                <UserCheck className="w-3 h-3" />
                                <span>Assign</span>
                              </button>
                            </div>
                          )}
                        </div>
                      </div>
                      );
                    })}
                  </div>

                  {hasMoreClusters && (
                    <div
                      ref={loadMoreSentinelRef}
                      data-testid="load-more-clusters-sentinel"
                      className="flex flex-col items-center justify-center gap-2 pt-3 pb-4"
                    >
                      <button
                        type="button"
                        data-testid="load-more-clusters-btn"
                        onClick={handleLoadMoreClusters}
                        className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius transition-colors"
                      >
                        Load More Groups (
                        {Math.min(UNNAMED_GROUPS_PAGE_SIZE, remainingClusters)} of{' '}
                        {remainingClusters.toLocaleString()} remaining)
                      </button>
                    </div>
                  )}
                </>
              )}
            </section>
          </>
        )}
      </div>

      <FaceContextModal
        open={contextModal !== null}
        faces={contextModal?.faces ?? []}
        initialIndex={contextModal?.initialIndex ?? 0}
        groupLabel={contextModal?.groupLabel ?? ''}
        onClose={closeFaceContext}
        onOpenInLoupe={handleOpenContextAssetInLoupe}
      />
    </div>
  );
}
