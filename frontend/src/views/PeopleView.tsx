import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Calendar,
  Check,
  CheckCheck,
  ChevronDown,
  Columns2,
  ExternalLink,
  Eye,
  EyeOff,
  FileCode2,
  Film,
  Flag,
  FolderPlus,
  GitMerge,
  Image as ImageIcon,
  Layers,
  MapPin,
  PawPrint,
  Pencil,
  Pin,
  RefreshCw,
  RotateCcw,
  Scissors,
  Search,
  Share2,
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
  AssetFlag,
  AssetSummary,
  CollectionOut,
  EntityType,
  EntityTypeFilter,
  FaceClusterOut,
  FaceDetectionOut,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonSummaryOut,
  SuggestionPersonSummaryOut,
  SuggestionsSortOrder,
} from '../api/types';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { FaceContextModal } from '../components/FaceContextModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import { formatUndoAction } from '../utils/labels';

const UNNAMED_GROUPS_PAGE_SIZE = 24;
const HIDDEN_GROUPS_PAGE_SIZE = 24;
const PERSON_ASSETS_PAGE_SIZE = 120;
const SUGGESTIONS_INITIAL_VISIBLE = 40;
const ALL_SUGGESTIONS_PAGE_SIZE = 60;

function formatDuration(sec?: number | null): string {
  if (sec === undefined || sec === null || !Number.isFinite(sec)) return 'VIDEO';
  const total = Math.max(0, Math.round(sec));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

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

interface SmartPersonComboboxProps {
  people: PersonSummaryOut[];
  value: string;
  ariaLabel: string;
  placeholder?: string;
  disabled?: boolean;
  testId?: string;
  submitTestId?: string;
  submitLabel?: string;
  entityType?: EntityType;
  leadingControl?: React.ReactNode;
  inputClassName?: string;
  onChange: (nextText: string) => void;
  onSelectExisting: (person: PersonSummaryOut) => void;
  onCreateNew: (name: string) => void;
}

function SmartPersonCombobox({
  people,
  value,
  ariaLabel,
  placeholder = 'Name new or pick existing…',
  disabled = false,
  testId,
  submitTestId,
  submitLabel,
  entityType = 'person',
  leadingControl,
  inputClassName = '',
  onChange,
  onSelectExisting,
  onCreateNew,
}: SmartPersonComboboxProps) {
  const eligiblePeople = people.filter((p) => p.id > 0);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const handledByMouseDownRef = useRef(false);

  const trimmed = value.trim();
  const lower = trimmed.toLowerCase();
  const matches = lower
    ? eligiblePeople.filter((p) => p.name.toLowerCase().includes(lower))
    : eligiblePeople;
  const visibleMatches = matches.slice(0, 50);
  const exactMatch = lower
    ? eligiblePeople.find((p) => p.name.toLowerCase() === lower) ?? null
    : null;
  const showCreateOption = trimmed.length > 0 && exactMatch === null;
  const totalOptions = visibleMatches.length + (showCreateOption ? 1 : 0);

  const commitExisting = (person: PersonSummaryOut) => {
    if (disabled) return;
    setOpen(false);
    setActiveIndex(0);
    onSelectExisting(person);
  };

  const commitCreate = (name: string) => {
    const clean = name.trim();
    if (!clean || disabled) return;
    setOpen(false);
    setActiveIndex(0);
    onCreateNew(clean);
  };

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!trimmed || disabled) return;
    if (exactMatch) {
      commitExisting(exactMatch);
    } else {
      commitCreate(trimmed);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        setActiveIndex(0);
      } else if (totalOptions > 0) {
        setActiveIndex((idx) => (idx + 1) % totalOptions);
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        setActiveIndex(Math.max(0, totalOptions - 1));
      } else if (totalOptions > 0) {
        setActiveIndex((idx) => (idx - 1 + totalOptions) % totalOptions);
      }
    } else if (e.key === 'Enter') {
      if (open && totalOptions > 0) {
        e.preventDefault();
        const clampedIdx = Math.min(activeIndex, totalOptions - 1);
        if (clampedIdx < visibleMatches.length) {
          commitExisting(visibleMatches[clampedIdx]!);
        } else if (showCreateOption) {
          commitCreate(trimmed);
        }
      }
      // If dropdown is closed, native form submit runs handleFormSubmit
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
    }
  };

  const resolvedSubmitLabel =
    submitLabel ?? (exactMatch ? 'Assign' : trimmed ? 'Create' : 'Name');

  return (
    <form onSubmit={handleFormSubmit} className="flex items-center gap-1.5 flex-1 min-w-[220px]">
      {leadingControl}
      <div className="relative flex-1 min-w-0">
        <div className="relative flex items-center">
          <input
            type="text"
            role="combobox"
            data-testid={testId}
            aria-label={ariaLabel}
            aria-expanded={open}
            aria-autocomplete="list"
            disabled={disabled}
            value={value}
            placeholder={placeholder}
            onFocus={() => {
              setOpen(true);
              setActiveIndex(0);
            }}
            onBlur={() => setOpen(false)}
            onChange={(e) => {
              onChange(e.target.value);
              setOpen(true);
              setActiveIndex(0);
            }}
            onKeyDown={handleKeyDown}
            className={`w-full h-7 pl-2 pr-6 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius disabled:opacity-50 ${inputClassName}`}
          />
          <ChevronDown className="pointer-events-none absolute right-1.5 w-3 h-3 text-[var(--mm-fg-muted)]" />
        </div>

        {open && (
          <div
            role="listbox"
            aria-label={`${ariaLabel} options`}
            className="absolute left-0 top-full mt-1 z-30 w-full min-w-[230px] max-h-56 overflow-y-auto border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1"
          >
            {visibleMatches.map((person, idx) => {
              const isHighlighted = idx === activeIndex;
              return (
                <button
                  key={person.id}
                  type="button"
                  role="option"
                  data-testid={testId ? `${testId}-option-${person.id}` : undefined}
                  aria-selected={isHighlighted}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    handledByMouseDownRef.current = true;
                    commitExisting(person);
                  }}
                  onClick={() => {
                    if (handledByMouseDownRef.current) {
                      handledByMouseDownRef.current = false;
                      return;
                    }
                    commitExisting(person);
                  }}
                  className={`w-full px-2.5 py-1.5 text-left text-xs flex items-center justify-between gap-2 transition-colors ${
                    isHighlighted
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-fg)]'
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
                    ) : person.entity_type === 'pet' ? (
                      <PawPrint className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                    ) : (
                      <Users className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                    )}
                    <span className="truncate font-medium">{person.name}</span>
                    {person.is_favorite && (
                      <Star className="w-3 h-3 fill-[var(--mm-warning)] text-[var(--mm-warning)] shrink-0" />
                    )}
                  </span>
                  <span className="flex items-center gap-1.5 shrink-0">
                    <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                      {person.asset_count}
                    </span>
                    <span className="text-[10px] text-[var(--mm-accent)]">Assign</span>
                  </span>
                </button>
              );
            })}

            {showCreateOption && (
              <button
                type="button"
                role="option"
                data-testid={testId ? `${testId}-create-option` : 'combobox-create-option'}
                aria-selected={activeIndex === visibleMatches.length}
                onMouseDown={(e) => {
                  e.preventDefault();
                  handledByMouseDownRef.current = true;
                  commitCreate(trimmed);
                }}
                onClick={() => {
                  if (handledByMouseDownRef.current) {
                    handledByMouseDownRef.current = false;
                    return;
                  }
                  commitCreate(trimmed);
                }}
                className={`w-full px-2.5 py-1.5 text-left text-xs flex items-center gap-1.5 transition-colors ${
                  visibleMatches.length > 0 ? 'border-t border-[var(--mm-border)]/70 mt-0.5 pt-1.5' : ''
                } ${
                  activeIndex === visibleMatches.length
                    ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                    : 'text-[var(--mm-accent)] hover:bg-[var(--mm-bg)]'
                }`}
              >
                <UserPlus className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">
                  Create &lsquo;{trimmed}&rsquo;
                  {entityType === 'pet' ? ' (Pet)' : ''}
                </span>
              </button>
            )}

            {visibleMatches.length === 0 && !showCreateOption && (
              <div className="px-2.5 py-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                Type a name to create a new {entityType === 'pet' ? 'pet' : 'person'}
              </div>
            )}
          </div>
        )}
      </div>

      <button
        type="submit"
        data-testid={submitTestId}
        disabled={!trimmed || disabled}
        className="inline-flex items-center gap-1 h-7 px-2.5 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius shrink-0"
      >
        {submitLabel ? (
          <GitMerge className="w-3 h-3" />
        ) : exactMatch ? (
          <UserCheck className="w-3 h-3" />
        ) : (
          <UserPlus className="w-3 h-3" />
        )}
        <span>{resolvedSubmitLabel}</span>
      </button>
    </form>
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
  manualCollections?: CollectionOut[];
  onBulkExportXmp?: (assetIds: number[]) => void;
  onBulkRetag?: (assetIds: number[]) => Promise<void> | void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
}

export function PeopleView({
  initialPersonId = null,
  undoSignal = 0,
  refreshSignal = 0,
  onClearInitialPerson,
  onConsumedInitialPerson,
  onOpenLoupeWithAssets,
  onPeopleChanged,
  manualCollections = [],
  onBulkExportXmp,
  onBulkRetag,
  onShareAssets,
  onSetLocation,
  onEditDate,
  onOpenCloudApproval,
  onCompareAssets,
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
  const [batchAssignDraft, setBatchAssignDraft] = useState('');
  const [batchEntityType, setBatchEntityType] = useState<EntityType>('person');
  const [batchEntityExplicit, setBatchEntityExplicit] = useState(false);

  // Cluster naming drafts keyed by cluster.id (powers unified SmartPersonCombobox)
  const [clusterNameDrafts, setClusterNameDrafts] = useState<Record<number, string>>({});
  const [clusterEntityDrafts, setClusterEntityDrafts] = useState<Record<number, EntityType>>({});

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

  // All Suggestions global review panel state
  const [showAllSuggestionsPanel, setShowAllSuggestionsPanel] = useState(false);
  const [allSuggestions, setAllSuggestions] = useState<FaceDetectionOut[]>([]);
  const [allSuggestionsPeople, setAllSuggestionsPeople] = useState<SuggestionPersonSummaryOut[]>([]);
  const [allSuggestionsTotalCount, setAllSuggestionsTotalCount] = useState(0);
  const [allSuggestionsGlobalTotal, setAllSuggestionsGlobalTotal] = useState(0);
  const [allSuggestionsFilterPersonId, setAllSuggestionsFilterPersonId] = useState<number | null>(
    null,
  );
  const [allSuggestionsSort, setAllSuggestionsSort] =
    useState<SuggestionsSortOrder>('confidence_desc');
  const [loadingAllSuggestions, setLoadingAllSuggestions] = useState(false);
  const [loadingMoreAllSuggestions, setLoadingMoreAllSuggestions] = useState(false);
  const [selectedGlobalSuggestionIds, setSelectedGlobalSuggestionIds] = useState<number[]>([]);
  const lastSelectedGlobalSuggestionIdRef = useRef<number | null>(null);
  const showAllSuggestionsPanelRef = useRef(showAllSuggestionsPanel);
  showAllSuggestionsPanelRef.current = showAllSuggestionsPanel;
  const allSuggestionsFilterPersonIdRef = useRef(allSuggestionsFilterPersonId);
  allSuggestionsFilterPersonIdRef.current = allSuggestionsFilterPersonId;
  const allSuggestionsSortRef = useRef(allSuggestionsSort);
  allSuggestionsSortRef.current = allSuggestionsSort;

  // Person Detail Photos tab multi-select & bulk actions state
  const [selectedPhotoIds, setSelectedPhotoIds] = useState<Set<number>>(new Set());
  const [lastClickedPhotoIndex, setLastClickedPhotoIndex] = useState<number | null>(null);
  const [bulkPhotoBusy, setBulkPhotoBusy] = useState(false);
  const [bulkCollectionOpen, setBulkCollectionOpen] = useState(false);
  const [fetchedCollections, setFetchedCollections] = useState<CollectionOut[] | null>(null);
  const [bulkPhotoFeedback, setBulkPhotoFeedback] = useState<string | null>(null);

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

  const loadAllSuggestions = useCallback(
    async (
      options: {
        silent?: boolean;
        append?: boolean;
        offset?: number;
        personId?: number | null;
        sort?: SuggestionsSortOrder;
      } = {},
    ) => {
      const silent = Boolean(options.silent);
      const append = Boolean(options.append);
      const offset = options.offset ?? 0;
      const personId =
        options.personId !== undefined
          ? options.personId
          : allSuggestionsFilterPersonIdRef.current;
      const sort = options.sort ?? allSuggestionsSortRef.current;
      if (append) {
        setLoadingMoreAllSuggestions(true);
      } else if (!silent) {
        setLoadingAllSuggestions(true);
      }
      try {
        const res = await apiClient.getAllSuggestions({
          entityType: entityFilter,
          personId,
          sort,
          limit: ALL_SUGGESTIONS_PAGE_SIZE,
          offset,
        });
        setAllSuggestionsPeople(res.people ?? []);
        setAllSuggestionsTotalCount(res.total_count);
        setAllSuggestionsGlobalTotal(res.global_total_count);
        setAllSuggestions((prev) => {
          if (!append) return res.suggestions ?? [];
          const seen = new Set(prev.map((f) => f.id));
          const merged = [...prev];
          for (const item of res.suggestions ?? []) {
            if (!seen.has(item.id)) {
              seen.add(item.id);
              merged.push(item);
            }
          }
          return merged;
        });
      } catch {
        if (!silent && !append) {
          setAllSuggestions([]);
          setAllSuggestionsTotalCount(0);
        }
      } finally {
        if (append) {
          setLoadingMoreAllSuggestions(false);
        } else if (!silent) {
          setLoadingAllSuggestions(false);
        }
      }
    },
    [entityFilter],
  );

  const flushPendingSilentRefresh = useCallback(() => {
    if (inFlightMutationsRef.current === 0 && pendingSilentRefreshRef.current) {
      pendingSilentRefreshRef.current = false;
      void loadOverview({ silent: true });
      if (showHiddenGroupsRef.current) {
        void loadHiddenClusters({ silent: true });
      }
      if (showAllSuggestionsPanelRef.current) {
        void loadAllSuggestions({ silent: true });
      }
    }
  }, [loadOverview, loadHiddenClusters, loadAllSuggestions]);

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
    if (!showAllSuggestionsPanel) return;
    setSelectedGlobalSuggestionIds([]);
    lastSelectedGlobalSuggestionIdRef.current = null;
    void loadAllSuggestions({
      personId: allSuggestionsFilterPersonId,
      sort: allSuggestionsSort,
      offset: 0,
    });
  }, [
    showAllSuggestionsPanel,
    allSuggestionsFilterPersonId,
    allSuggestionsSort,
    loadAllSuggestions,
  ]);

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
    if (showAllSuggestionsPanelRef.current) {
      void loadAllSuggestions({ silent: true });
    }
  }, [refreshSignal, loadOverview, loadHiddenClusters, loadAllSuggestions]);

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
    setSelectedPhotoIds(new Set());
    setLastClickedPhotoIndex(null);
    setBulkCollectionOpen(false);
    setBulkPhotoFeedback(null);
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

  // Clear photo selection on Escape when viewing Person Detail Photos tab
  useEffect(() => {
    if (selectedPersonId === null || detailTab !== 'photos' || selectedPhotoIds.size === 0) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (contextModal !== null) return;
      if (isEditableTarget(e.target)) return;
      setSelectedPhotoIds(new Set());
      setLastClickedPhotoIndex(null);
      setBulkCollectionOpen(false);
      setBulkPhotoFeedback(null);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedPersonId, detailTab, selectedPhotoIds.size, contextModal]);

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
      if (showAllSuggestionsPanelRef.current) {
        await loadAllSuggestions({ silent: true });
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
    loadAllSuggestions,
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
    options: { fromHidden?: boolean; nameOverride?: string } = {},
  ) => {
    const fromHidden = Boolean(options.fromHidden);
    const name = (options.nameOverride ?? clusterNameDrafts[cluster.id] ?? '').trim();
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
    options: { fromHidden?: boolean; targetPersonId?: number; fromCombobox?: boolean } = {},
  ) => {
    const fromHidden = Boolean(options.fromHidden);
    const fromCombobox = Boolean(options.fromCombobox);
    const targetPersonId = options.targetPersonId;
    if (targetPersonId === undefined || !Number.isFinite(targetPersonId) || targetPersonId <= 0) {
      return;
    }
    if (pendingClusterIdsRef.current.has(cluster.id)) return;
    const prevTarget = overviewRef.current?.people.find((p) => p.id === targetPersonId) ?? null;
    const prevDraftText = clusterNameDrafts[cluster.id] ?? '';
    const sampleFaceIds = getClusterSampleFaceIds(cluster);
    const payload: { person_id: number; sample_face_ids?: number[] } = {
      person_id: targetPersonId,
    };
    if (sampleFaceIds.length > 0) {
      payload.sample_face_ids = sampleFaceIds;
    }

    // 0ms optimistic update: immediately hide cluster & bump target person's counts
    if (fromCombobox) {
      setClusterNameDrafts((prev) => ({ ...prev, [cluster.id]: '' }));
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
        if (fromCombobox && prevDraftText) {
          setClusterNameDrafts((prev) => ({ ...prev, [cluster.id]: prevDraftText }));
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

  const handleBatchAssignOrMergeClusters = async (
    target:
      | { kind: 'existing'; person: PersonSummaryOut }
      | { kind: 'create'; name: string },
  ) => {
    const currentClusters = overviewRef.current?.clusters ?? [];
    const targetIdSet = new Set(selectedClusterIds);
    const targets = currentClusters.filter(
      (c) => targetIdSet.has(c.id) && !pendingClusterIdsRef.current.has(c.id),
    );
    if (targets.length === 0) return;

    const totalFaces = targets.reduce((acc, c) => acc + c.face_count, 0);
    const removedIdSet = new Set(targets.map((c) => c.id));
    const prevDraft = batchAssignDraft;

    setSelectedClusterIds([]);
    lastSelectedClusterIdRef.current = null;
    setBatchAssignDraft('');
    for (const c of targets) {
      markClusterPending(c.id, true);
    }
    setBusy('batch-assign-clusters');
    inFlightMutationsRef.current += 1;

    if (target.kind === 'existing') {
      const targetPersonId = target.person.id;
      const prevTarget =
        overviewRef.current?.people.find((p) => p.id === targetPersonId) ?? target.person;

      markPersonSaving(targetPersonId, true);
      commitOverviewUpdate((prev) => {
        const nextClusters = prev.clusters.filter((c) => !removedIdSet.has(c.id));
        const nextPeople = sortPeopleList(
          prev.people.map((p) =>
            p.id === targetPersonId
              ? {
                  ...p,
                  face_count: p.face_count + totalFaces,
                  asset_count: p.asset_count + totalFaces,
                }
              : p,
          ),
        );
        return {
          ...prev,
          people: nextPeople,
          clusters: nextClusters,
          stats: {
            ...prev.stats,
            unnamed_clusters: Math.max(0, prev.stats.unnamed_clusters - targets.length),
            assigned_faces: prev.stats.assigned_faces + totalFaces,
          },
        };
      });

      const failedToRestore: FaceClusterOut[] = [];
      let succeededCount = 0;
      let latestPerson: PersonSummaryOut | null = null;
      let lastBatchUuid: string | null = null;
      let sawStaleError = false;
      let lastErrorMessage: string | null = null;

      try {
        for (const cluster of targets) {
          const sampleFaceIds = getClusterSampleFaceIds(cluster);
          const payload: { person_id: number; sample_face_ids?: number[] } = {
            person_id: targetPersonId,
          };
          if (sampleFaceIds.length > 0) {
            payload.sample_face_ids = sampleFaceIds;
          }
          try {
            const res = await apiClient.nameCluster(cluster.id, payload);
            succeededCount += 1;
            latestPerson = res.person;
            if (res.batch_uuid) lastBatchUuid = res.batch_uuid;
            const resolvedCid = res.resolved_cluster_id;
            if (resolvedCid !== undefined && resolvedCid !== null && resolvedCid !== cluster.id) {
              commitOverviewUpdate((prev) => ({
                ...prev,
                clusters: prev.clusters.filter((c) => c.id !== resolvedCid),
              }));
            }
          } catch (err) {
            const formatted = formatPeopleError(err, 'Failed to assign selected group', {
              clusterAction: true,
            });
            lastErrorMessage = formatted.text;
            if (formatted.isStaleCluster) {
              sawStaleError = true;
            } else {
              failedToRestore.push(cluster);
            }
          } finally {
            markClusterPending(cluster.id, false);
          }
        }

        markPersonSaving(targetPersonId, false);

        if (failedToRestore.length > 0) {
          const failedFaces = failedToRestore.reduce((acc, c) => acc + c.face_count, 0);
          commitOverviewUpdate((prev) => {
            let nextClusters = prev.clusters;
            for (const c of failedToRestore) {
              nextClusters = upsertCluster(nextClusters, c);
            }
            const nextPeople = latestPerson
              ? upsertPersonForFilter(prev.people, latestPerson, entityFilter)
              : sortPeopleList(
                  prev.people.map((p) => (p.id === targetPersonId ? prevTarget : p)),
                );
            return {
              ...prev,
              people: nextPeople,
              clusters: nextClusters,
              latest_undo_batch_uuid: lastBatchUuid ?? prev.latest_undo_batch_uuid,
              stats: {
                ...prev.stats,
                unnamed_clusters: nextClusters.length,
                assigned_faces: Math.max(0, prev.stats.assigned_faces - failedFaces),
              },
            };
          });
          showToast(
            lastErrorMessage ??
              `Assigned ${succeededCount} of ${targets.length} groups (${failedToRestore.length} failed)`,
            'error',
          );
        } else {
          commitOverviewUpdate((prev) => {
            const nextPeople = latestPerson
              ? upsertPersonForFilter(prev.people, latestPerson, entityFilter)
              : prev.people;
            return {
              ...prev,
              people: nextPeople,
              latest_undo_batch_uuid: lastBatchUuid ?? prev.latest_undo_batch_uuid,
              stats: {
                ...prev.stats,
                named_people: nextPeople.length,
                unnamed_clusters: prev.clusters.length,
              },
            };
          });
          if (sawStaleError) {
            showToast(
              lastErrorMessage ??
                'Some face groups changed while assigning. The list has been refreshed.',
              'error',
            );
            void loadOverview({ silent: true });
          } else {
            const targetName = latestPerson?.name ?? target.person.name;
            showToast(
              `Assigned ${succeededCount} face ${succeededCount === 1 ? 'group' : 'groups'} to "${targetName}" (Ctrl+Z to undo last)`,
            );
          }
        }
      } finally {
        markPersonSaving(targetPersonId, false);
        setBusy(null);
        inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
        flushPendingSilentRefresh();
      }
      return;
    }

    // Create a new named person from the first selected group, then merge remaining groups into them
    const trimmedName = target.name.trim();
    if (!trimmedName) {
      for (const c of targets) markClusterPending(c.id, false);
      setBusy(null);
      inFlightMutationsRef.current = Math.max(0, inFlightMutationsRef.current - 1);
      return;
    }

    const allSelectedArePets = targets.every((c) => c.entity_type === 'pet');
    const effectiveType: EntityType = batchEntityExplicit
      ? batchEntityType
      : allSelectedArePets
        ? 'pet'
        : 'person';
    const tempId = -(++optimisticIdSeqRef.current);
    const firstCover = targets.flatMap((c) => c.sample_faces)[0] ?? null;
    const optimisticPerson: PersonSummaryOut = {
      id: tempId,
      name: trimmedName,
      entity_type: effectiveType,
      face_count: totalFaces,
      asset_count: totalFaces,
      suggestion_count: 0,
      cover_face_id: firstCover?.id ?? null,
      cover_crop_url: firstCover?.crop_url ?? null,
      is_favorite: false,
      created_at: new Date().toISOString(),
    };

    markPersonSaving(tempId, true);
    commitOverviewUpdate((prev) => {
      const nextPeople = upsertPersonForFilter(prev.people, optimisticPerson, entityFilter);
      const nextClusters = prev.clusters.filter((c) => !removedIdSet.has(c.id));
      return {
        ...prev,
        people: nextPeople,
        clusters: nextClusters,
        stats: {
          ...prev.stats,
          named_people: nextPeople.length,
          unnamed_clusters: Math.max(0, prev.stats.unnamed_clusters - targets.length),
          assigned_faces: prev.stats.assigned_faces + totalFaces,
        },
      };
    });

    let createdPerson: PersonSummaryOut | null = null;
    let latestPerson: PersonSummaryOut | null = null;
    let lastBatchUuid: string | null = null;
    let succeededCount = 0;
    const failedToRestore: FaceClusterOut[] = [];
    let sawStaleError = false;
    let lastErrorMessage: string | null = null;

    try {
      const firstCluster = targets[0]!;
      const firstSampleIds = getClusterSampleFaceIds(firstCluster);
      const firstPayload: {
        name: string;
        entity_type?: EntityType;
        sample_face_ids?: number[];
      } =
        effectiveType === 'pet' || batchEntityExplicit
          ? { name: trimmedName, entity_type: effectiveType }
          : { name: trimmedName };
      if (firstSampleIds.length > 0) {
        firstPayload.sample_face_ids = firstSampleIds;
      }

      try {
        const firstRes = await apiClient.nameCluster(firstCluster.id, firstPayload);
        createdPerson = firstRes.person;
        latestPerson = firstRes.person;
        lastBatchUuid = firstRes.batch_uuid;
        succeededCount = 1;
        markPersonSaving(tempId, false);
        if (targets.length > 1) {
          markPersonSaving(createdPerson.id, true);
        }
        commitOverviewUpdate((prev) => {
          const withoutTemp = prev.people.filter((p) => p.id !== tempId);
          const nextPeople = upsertPersonForFilter(
            withoutTemp,
            {
              ...firstRes.person,
              face_count:
                targets.length > 1 ? Math.max(firstRes.person.face_count, totalFaces) : firstRes.person.face_count,
              asset_count:
                targets.length > 1 ? Math.max(firstRes.person.asset_count, totalFaces) : firstRes.person.asset_count,
            },
            entityFilter,
          );
          return {
            ...prev,
            people: nextPeople,
            latest_undo_batch_uuid: firstRes.batch_uuid,
            stats: {
              ...prev.stats,
              named_people: nextPeople.length,
            },
          };
        });
      } catch (err) {
        markPersonSaving(tempId, false);
        const formatted = formatPeopleError(err, `Failed to name "${trimmedName}"`, {
          clusterAction: true,
        });
        lastErrorMessage = formatted.text;
        if (formatted.isStaleCluster) {
          sawStaleError = true;
        } else {
          failedToRestore.push(...targets);
          setBatchAssignDraft(prevDraft || trimmedName);
        }
      } finally {
        markClusterPending(firstCluster.id, false);
      }

      if (createdPerson) {
        for (const cluster of targets.slice(1)) {
          const sampleFaceIds = getClusterSampleFaceIds(cluster);
          const payload: { person_id: number; sample_face_ids?: number[] } = {
            person_id: createdPerson.id,
          };
          if (sampleFaceIds.length > 0) {
            payload.sample_face_ids = sampleFaceIds;
          }
          try {
            const res = await apiClient.nameCluster(cluster.id, payload);
            succeededCount += 1;
            latestPerson = res.person;
            if (res.batch_uuid) lastBatchUuid = res.batch_uuid;
          } catch (err) {
            const formatted = formatPeopleError(err, 'Failed to merge selected group', {
              clusterAction: true,
            });
            lastErrorMessage = formatted.text;
            if (formatted.isStaleCluster) {
              sawStaleError = true;
            } else {
              failedToRestore.push(cluster);
            }
          } finally {
            markClusterPending(cluster.id, false);
          }
        }
        markPersonSaving(createdPerson.id, false);
      } else {
        for (const cluster of targets.slice(1)) {
          markClusterPending(cluster.id, false);
        }
      }

      if (!createdPerson) {
        commitOverviewUpdate((prev) => {
          const nextPeople = prev.people.filter((p) => p.id !== tempId);
          let nextClusters = prev.clusters;
          for (const c of failedToRestore) {
            nextClusters = upsertCluster(nextClusters, c);
          }
          return {
            ...prev,
            people: nextPeople,
            clusters: nextClusters,
            stats: {
              ...prev.stats,
              named_people: nextPeople.length,
              unnamed_clusters: nextClusters.length,
              assigned_faces: Math.max(0, prev.stats.assigned_faces - totalFaces),
            },
          };
        });
        showToast(lastErrorMessage ?? `Failed to create "${trimmedName}"`, 'error');
        if (sawStaleError) {
          void loadOverview({ silent: true });
        }
      } else if (failedToRestore.length > 0) {
        const failedFaces = failedToRestore.reduce((acc, c) => acc + c.face_count, 0);
        commitOverviewUpdate((prev) => {
          let nextClusters = prev.clusters;
          for (const c of failedToRestore) {
            nextClusters = upsertCluster(nextClusters, c);
          }
          const nextPeople = latestPerson
            ? upsertPersonForFilter(prev.people, latestPerson, entityFilter)
            : prev.people;
          return {
            ...prev,
            people: nextPeople,
            clusters: nextClusters,
            latest_undo_batch_uuid: lastBatchUuid ?? prev.latest_undo_batch_uuid,
            stats: {
              ...prev.stats,
              unnamed_clusters: nextClusters.length,
              assigned_faces: Math.max(0, prev.stats.assigned_faces - failedFaces),
            },
          };
        });
        showToast(
          lastErrorMessage ??
            `Merged ${succeededCount} of ${targets.length} groups into "${createdPerson.name}" (${failedToRestore.length} failed)`,
          'error',
        );
      } else {
        commitOverviewUpdate((prev) => {
          const nextPeople = latestPerson
            ? upsertPersonForFilter(prev.people, latestPerson, entityFilter)
            : prev.people;
          return {
            ...prev,
            people: nextPeople,
            latest_undo_batch_uuid: lastBatchUuid ?? prev.latest_undo_batch_uuid,
            stats: {
              ...prev.stats,
              named_people: nextPeople.length,
              unnamed_clusters: prev.clusters.length,
            },
          };
        });
        if (sawStaleError) {
          showToast(
            lastErrorMessage ??
              'Some face groups changed while merging. The list has been refreshed.',
            'error',
          );
          void loadOverview({ silent: true });
        } else {
          showToast(
            `Merged ${succeededCount} face ${succeededCount === 1 ? 'group' : 'groups'} into "${(latestPerson ?? createdPerson).name}" (Ctrl+Z to undo last)`,
          );
        }
      }
    } finally {
      markPersonSaving(tempId, false);
      if (createdPerson) markPersonSaving(createdPerson.id, false);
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

    const prevAllSuggestions = allSuggestions;
    const prevAllSuggestionsPeople = allSuggestionsPeople;
    const prevAllSuggestionsTotal = allSuggestionsTotalCount;
    const prevAllSuggestionsGlobal = allSuggestionsGlobalTotal;
    const prevSelectedGlobal = selectedGlobalSuggestionIds;

    // 0ms optimistic update: clear suggestion badges & bump face counts immediately
    if (showAllSuggestionsPanelRef.current) {
      setAllSuggestions([]);
      setAllSuggestionsPeople([]);
      setAllSuggestionsTotalCount(0);
      setAllSuggestionsGlobalTotal(0);
      setSelectedGlobalSuggestionIds([]);
      lastSelectedGlobalSuggestionIdRef.current = null;
    }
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
      if (showAllSuggestionsPanelRef.current) {
        setAllSuggestions(prevAllSuggestions);
        setAllSuggestionsPeople(prevAllSuggestionsPeople);
        setAllSuggestionsTotalCount(prevAllSuggestionsTotal);
        setAllSuggestionsGlobalTotal(prevAllSuggestionsGlobal);
        setSelectedGlobalSuggestionIds(prevSelectedGlobal);
      }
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

  const handleToggleGlobalSuggestionSelect = useCallback(
    (faceId: number, shiftKey: boolean) => {
      if (shiftKey && lastSelectedGlobalSuggestionIdRef.current !== null) {
        const anchorIdx = allSuggestions.findIndex(
          (f) => f.id === lastSelectedGlobalSuggestionIdRef.current,
        );
        const targetIdx = allSuggestions.findIndex((f) => f.id === faceId);
        if (anchorIdx >= 0 && targetIdx >= 0) {
          const start = Math.min(anchorIdx, targetIdx);
          const end = Math.max(anchorIdx, targetIdx);
          const rangeIds = allSuggestions.slice(start, end + 1).map((f) => f.id);
          setSelectedGlobalSuggestionIds((prev) => {
            const merged = new Set(prev);
            for (const id of rangeIds) merged.add(id);
            return Array.from(merged);
          });
          lastSelectedGlobalSuggestionIdRef.current = faceId;
          return;
        }
      }
      setSelectedGlobalSuggestionIds((prev) =>
        prev.includes(faceId) ? prev.filter((id) => id !== faceId) : [...prev, faceId],
      );
      lastSelectedGlobalSuggestionIdRef.current = faceId;
    },
    [allSuggestions],
  );

  const handleSelectAllLoadedGlobalSuggestions = useCallback(() => {
    setSelectedGlobalSuggestionIds(allSuggestions.map((f) => f.id));
    lastSelectedGlobalSuggestionIdRef.current =
      allSuggestions[allSuggestions.length - 1]?.id ?? null;
  }, [allSuggestions]);

  const handleClearGlobalSuggestionSelection = useCallback(() => {
    setSelectedGlobalSuggestionIds([]);
    lastSelectedGlobalSuggestionIdRef.current = null;
  }, []);

  const runGlobalSuggestionBatchAction = async (
    mode: 'confirm' | 'reject',
    faceIds: number[],
  ) => {
    const uniqueIds = Array.from(new Set(faceIds));
    if (uniqueIds.length === 0) return;

    const targetSet = new Set(uniqueIds);
    const affectedFaces = allSuggestions.filter((f) => targetSet.has(f.id));
    const removedCount = affectedFaces.length > 0 ? affectedFaces.length : uniqueIds.length;
    const perPersonRemoved = new Map<number, number>();
    for (const f of affectedFaces) {
      if (f.suggested_person_id !== null) {
        perPersonRemoved.set(
          f.suggested_person_id,
          (perPersonRemoved.get(f.suggested_person_id) ?? 0) + 1,
        );
      }
    }

    const prevSuggestions = allSuggestions;
    const prevPeopleSummary = allSuggestionsPeople;
    const prevTotal = allSuggestionsTotalCount;
    const prevGlobalTotal = allSuggestionsGlobalTotal;
    const prevSelected = selectedGlobalSuggestionIds;
    const prevOverview = overviewRef.current;

    // 0ms optimistic removal & count sync across All Suggestions panel and People overview
    setSelectedGlobalSuggestionIds((prev) => prev.filter((id) => !targetSet.has(id)));
    if (
      lastSelectedGlobalSuggestionIdRef.current !== null &&
      targetSet.has(lastSelectedGlobalSuggestionIdRef.current)
    ) {
      lastSelectedGlobalSuggestionIdRef.current = null;
    }
    setAllSuggestions((prev) => prev.filter((f) => !targetSet.has(f.id)));
    setAllSuggestionsTotalCount((prev) => Math.max(0, prev - removedCount));
    setAllSuggestionsGlobalTotal((prev) => Math.max(0, prev - removedCount));
    setAllSuggestionsPeople((prev) =>
      prev
        .map((p) => {
          const dec = perPersonRemoved.get(p.person_id) ?? 0;
          return dec > 0 ? { ...p, suggestion_count: Math.max(0, p.suggestion_count - dec) } : p;
        })
        .filter((p) => p.suggestion_count > 0),
    );
    commitOverviewUpdate((prev) => ({
      ...prev,
      people: sortPeopleList(
        prev.people.map((p) => {
          const dec = perPersonRemoved.get(p.id) ?? 0;
          if (dec <= 0) return p;
          return {
            ...p,
            suggestion_count: Math.max(0, p.suggestion_count - dec),
            face_count: mode === 'confirm' ? p.face_count + dec : p.face_count,
          };
        }),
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

    setBusy(`global-sug-${mode}`);
    inFlightMutationsRef.current += 1;
    try {
      if (mode === 'confirm') {
        const res = await apiClient.confirmGlobalSuggestions(uniqueIds);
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
          };
        });
        showToast(
          `Confirmed ${res.confirmed_count} suggestion${res.confirmed_count === 1 ? '' : 's'}${
            res.affected_people_count > 1 ? ` across ${res.affected_people_count} people` : ''
          } (Ctrl+Z to undo)`,
        );
      } else {
        const res = await apiClient.rejectGlobalSuggestions(uniqueIds);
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
          };
        });
        showToast(
          `Rejected ${res.rejected_count} suggestion${res.rejected_count === 1 ? '' : 's'} — won't suggest again (Ctrl+Z to undo)`,
        );
      }
    } catch (err) {
      // Clean rollback on failure
      setAllSuggestions(prevSuggestions);
      setAllSuggestionsPeople(prevPeopleSummary);
      setAllSuggestionsTotalCount(prevTotal);
      setAllSuggestionsGlobalTotal(prevGlobalTotal);
      setSelectedGlobalSuggestionIds(prevSelected);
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

  // Person Detail Photos tab multi-select & bulk actions
  const togglePersonPhotoSelected = useCallback(
    (idx: number, shiftKey: boolean) => {
      const target = personAssets[idx];
      if (!target) return;
      setSelectedPhotoIds((prev) => {
        const next = new Set(prev);
        if (shiftKey && lastClickedPhotoIndex !== null) {
          const lo = Math.max(0, Math.min(lastClickedPhotoIndex, idx));
          const hi = Math.min(personAssets.length - 1, Math.max(lastClickedPhotoIndex, idx));
          for (let i = lo; i <= hi; i += 1) {
            const a = personAssets[i];
            if (a) next.add(a.id);
          }
        } else if (next.has(target.id)) {
          next.delete(target.id);
        } else {
          next.add(target.id);
        }
        return next;
      });
      setLastClickedPhotoIndex(idx);
      setBulkPhotoFeedback(null);
    },
    [personAssets, lastClickedPhotoIndex],
  );

  const bulkCollectionsList =
    manualCollections.length > 0 ? manualCollections : (fetchedCollections ?? []);

  const handleToggleBulkCollections = async () => {
    const nextOpen = !bulkCollectionOpen;
    setBulkCollectionOpen(nextOpen);
    if (nextOpen && manualCollections.length === 0 && fetchedCollections === null) {
      try {
        const res = await apiClient.getCollections('manual');
        setFetchedCollections(res.items ?? []);
      } catch {
        setFetchedCollections([]);
      }
    }
  };

  const runBulkPhotoPatch = async (patch: { rating?: number; flag?: AssetFlag }, label: string) => {
    const ids = Array.from(selectedPhotoIds);
    if (ids.length === 0 || bulkPhotoBusy) return;
    setBulkPhotoBusy(true);
    setBulkPhotoFeedback(null);
    try {
      await Promise.all(ids.map((id) => apiClient.patchAsset(id, patch)));
      const idSet = new Set(ids);
      setPersonAssets((prev) =>
        prev.map((a) =>
          idSet.has(a.id)
            ? {
                ...a,
                ...(patch.rating !== undefined ? { rating: patch.rating } : {}),
                ...(patch.flag !== undefined ? { flag: patch.flag } : {}),
              }
            : a,
        ),
      );
      setBulkPhotoFeedback(`${label} (${ids.length})`);
    } catch (err) {
      setBulkPhotoFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkPhotoBusy(false);
    }
  };

  const runBulkPhotoAddToCollection = async (col: CollectionOut) => {
    const ids = Array.from(selectedPhotoIds);
    if (ids.length === 0 || bulkPhotoBusy) return;
    setBulkCollectionOpen(false);
    setBulkPhotoBusy(true);
    setBulkPhotoFeedback(null);
    try {
      await apiClient.addCollectionItems(col.id, ids);
      setBulkPhotoFeedback(`Added ${ids.length} to "${col.name}"`);
    } catch (err) {
      setBulkPhotoFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkPhotoBusy(false);
    }
  };

  const runBulkPhotoExportXmp = async () => {
    const ids = Array.from(selectedPhotoIds);
    if (ids.length === 0 || bulkPhotoBusy) return;
    if (onBulkExportXmp) {
      onBulkExportXmp(ids);
      return;
    }
    setBulkPhotoBusy(true);
    setBulkPhotoFeedback(null);
    try {
      const res = await apiClient.exportXmp({ asset_ids: ids, mode: 'export_bundle' });
      setBulkPhotoFeedback(`Exported ${res.exported_count} .xmp`);
    } catch (err) {
      setBulkPhotoFeedback(`Export failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkPhotoBusy(false);
    }
  };

  const runBulkPhotoRetag = async () => {
    const ids = Array.from(selectedPhotoIds);
    if (ids.length === 0 || bulkPhotoBusy) return;
    setBulkPhotoBusy(true);
    setBulkPhotoFeedback(null);
    try {
      if (onBulkRetag) {
        await onBulkRetag(ids);
      } else {
        await Promise.all(ids.map((id) => apiClient.retagAssetVlm(id)));
      }
      setBulkPhotoFeedback(`Queued ${ids.length} for re-tag`);
    } catch (err) {
      setBulkPhotoFeedback(`Re-tag failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkPhotoBusy(false);
    }
  };

  const handleSharePersonPhotos = useCallback(
    (ids: number[]) => {
      if (!onShareAssets || ids.length === 0) return;
      const personName = personDetail?.name;
      const title =
        ids.length === 1
          ? (personAssets.find((a) => a.id === ids[0])?.filename ??
              (personName ? `${personName} Photo` : 'Shared Photo'))
          : personName
            ? `${personName} (${ids.length} photos)`
            : `${ids.length} Selected Photos`;
      onShareAssets(ids, title);
    },
    [onShareAssets, personDetail?.name, personAssets],
  );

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
    setAllSuggestionsFilterPersonId(null);
    setSelectedGlobalSuggestionIds([]);
    lastSelectedGlobalSuggestionIdRef.current = null;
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
        className="relative flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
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
            {onShareAssets && detailTab === 'photos' && personAssets.length > 0 && (
              <button
                type="button"
                data-testid="person-detail-share-btn"
                onClick={() => {
                  const ids =
                    selectedPhotoIds.size > 0
                      ? Array.from(selectedPhotoIds)
                      : personAssets.map((a) => a.id);
                  handleSharePersonPhotos(ids);
                }}
                title={
                  selectedPhotoIds.size > 0
                    ? `Share ${selectedPhotoIds.size} selected photo${selectedPhotoIds.size === 1 ? '' : 's'}`
                    : `Share loaded photos of ${personDetail?.name ?? 'this person'}`
                }
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius transition-colors"
              >
                <Share2 className="w-3.5 h-3.5" />
                <span>
                  {selectedPhotoIds.size > 0 ? `Share (${selectedPhotoIds.size})` : 'Share'}
                </span>
              </button>
            )}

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

        <div
          ref={personDetailScrollRef}
          className={`flex-1 overflow-y-auto p-4 space-y-5 ${
            detailTab === 'photos' && selectedPhotoIds.size > 0 ? 'pb-20' : ''
          }`}
        >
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
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">
                          {selectedPhotoIds.size > 0
                            ? `${selectedPhotoIds.size} photo${selectedPhotoIds.size === 1 ? '' : 's'} selected · Shift+click for range · Esc to clear`
                            : 'Click checkbox or Ctrl/Shift+click photos to select & share'}
                        </span>
                        <div className="flex items-center gap-2">
                          {personAssetsTotalCount > personAssets.length && (
                            <span
                              data-testid="person-assets-progress"
                              className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                            >
                              Showing {personAssets.length.toLocaleString()} of{' '}
                              {personAssetsTotalCount.toLocaleString()} photos
                            </span>
                          )}
                          <button
                            type="button"
                            data-testid="person-photos-select-all-top"
                            onClick={() => {
                              if (selectedPhotoIds.size === personAssets.length) {
                                setSelectedPhotoIds(new Set());
                                setLastClickedPhotoIndex(null);
                                setBulkCollectionOpen(false);
                                setBulkPhotoFeedback(null);
                              } else {
                                setSelectedPhotoIds(new Set(personAssets.map((a) => a.id)));
                                setLastClickedPhotoIndex(personAssets.length - 1);
                                setBulkPhotoFeedback(null);
                              }
                            }}
                            className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors"
                          >
                            {selectedPhotoIds.size === personAssets.length
                              ? 'Clear Selection'
                              : personAssetsTotalCount > personAssets.length
                                ? `Select All Loaded (${personAssets.length})`
                                : `Select All (${personAssets.length})`}
                          </button>
                        </div>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
                        {personAssets.map((asset, idx) => {
                          const isMultiSelected = selectedPhotoIds.has(asset.id);
                          const isRejected = asset.flag === 'reject';
                          return (
                            <div
                              key={asset.id}
                              role="button"
                              tabIndex={0}
                              data-testid={`person-photo-tile-${asset.id}`}
                              data-multi-selected={isMultiSelected ? 'true' : 'false'}
                              onClick={(e) => {
                                if (e.shiftKey) {
                                  e.preventDefault();
                                  togglePersonPhotoSelected(idx, true);
                                  return;
                                }
                                if (e.ctrlKey || e.metaKey) {
                                  e.preventDefault();
                                  togglePersonPhotoSelected(idx, false);
                                  return;
                                }
                                setLastClickedPhotoIndex(idx);
                                onOpenLoupeWithAssets(personAssets, idx);
                              }}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' || e.key === ' ') {
                                  e.preventDefault();
                                  onOpenLoupeWithAssets(personAssets, idx);
                                }
                              }}
                              className={`group relative aspect-square overflow-hidden mm-radius bg-[var(--mm-bg-elevated)] cursor-pointer text-left border focus:outline-none transition-[border-color,opacity] ${
                                isMultiSelected
                                  ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] z-10'
                                  : 'border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)]'
                              } ${isRejected ? 'opacity-45' : 'opacity-100'}`}
                            >
                              {asset.grid_url || asset.micro_url ? (
                                <img
                                  src={asset.grid_url || asset.micro_url || ''}
                                  alt={asset.filename}
                                  loading="lazy"
                                  decoding="async"
                                  className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                                />
                              ) : (
                                <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] px-1">
                                  {asset.filename}
                                </div>
                              )}

                              {/* Top-left selection checkbox & media badges */}
                              <div className="absolute top-1.5 left-1.5 z-20 flex items-center gap-1 pointer-events-none">
                                <button
                                  type="button"
                                  role="checkbox"
                                  aria-checked={isMultiSelected}
                                  aria-label={`Select ${asset.filename}`}
                                  data-testid={`person-photo-select-${asset.id}`}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    togglePersonPhotoSelected(idx, e.shiftKey);
                                  }}
                                  className={`pointer-events-auto w-5 h-5 rounded flex items-center justify-center border shadow transition-opacity ${
                                    isMultiSelected
                                      ? 'opacity-100 bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[#11121a]'
                                      : selectedPhotoIds.size > 0
                                        ? 'opacity-90 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                        : 'opacity-0 group-hover:opacity-100 focus:opacity-100 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                  }`}
                                >
                                  <Check className="w-3 h-3 stroke-[3]" />
                                </button>

                                {asset.media_type === 'video' && (
                                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-white rounded">
                                    <Film className="w-2.5 h-2.5" />
                                    {formatDuration(asset.duration_sec)}
                                  </span>
                                )}
                                {asset.has_live_photo && (
                                  <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-warning)] rounded">
                                    LIVE
                                  </span>
                                )}
                                {asset.has_raw_pair && (
                                  <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-[var(--mm-accent)] rounded">
                                    RAW
                                  </span>
                                )}
                                {(asset.burst_count ?? 1) > 1 && (
                                  <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/80 text-white border border-white/20 rounded">
                                    <Layers className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                                    <span>{asset.burst_count}</span>
                                  </span>
                                )}
                              </div>

                              {/* Top-right Pick / Reject badge */}
                              {asset.flag !== 'none' && (
                                <div
                                  className="absolute top-1.5 right-1.5 w-5 h-5 rounded-full flex items-center justify-center shadow pointer-events-none"
                                  style={{
                                    backgroundColor:
                                      asset.flag === 'pick'
                                        ? 'var(--mm-success)'
                                        : 'var(--mm-danger)',
                                    color: '#11121a',
                                  }}
                                  title={asset.flag === 'pick' ? 'Picked' : 'Rejected'}
                                >
                                  {asset.flag === 'pick' ? (
                                    <Check className="w-3 h-3 stroke-[3]" />
                                  ) : (
                                    <X className="w-3 h-3 stroke-[3]" />
                                  )}
                                </div>
                              )}

                              {asset.rating > 0 && (
                                <StarRatingBadge
                                  rating={asset.rating}
                                  testId={`person-tile-stars-${asset.id}`}
                                  className="absolute bottom-1.5 right-1.5 z-10"
                                />
                              )}

                              {/* Bottom filename strip on hover */}
                              <div className="pointer-events-none absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent opacity-0 group-hover:opacity-100 transition-opacity">
                                <span
                                  className={`block truncate text-[10px] text-white/90 ${
                                    asset.rating > 0 ? 'pr-20' : ''
                                  }`}
                                >
                                  {asset.filename}
                                </span>
                              </div>
                            </div>
                          );
                        })}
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
                      {onShareAssets && (
                        <button
                          type="button"
                          data-testid="faces-tab-share-btn"
                          onClick={() => {
                            const selectedSet = new Set(selectedFaceIds);
                            const uniqueAssetIds = Array.from(
                              new Set(
                                personDetail.recent_faces
                                  .filter((f) => selectedSet.has(f.id))
                                  .map((f) => f.asset_id),
                              ),
                            );
                            if (uniqueAssetIds.length > 0) {
                              handleSharePersonPhotos(uniqueAssetIds);
                            }
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 mm-radius"
                        >
                          <Share2 className="w-3.5 h-3.5" />
                          <span>Share Photos</span>
                        </button>
                      )}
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

        {/* Floating Bulk Action Bar for Person Photos Selection */}
        {detailTab === 'photos' && selectedPhotoIds.size > 0 && (
          <div
            role="region"
            aria-label="Bulk photo actions"
            data-testid="person-photo-bulk-bar"
            className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 max-w-[95%] flex flex-wrap items-center gap-2 px-3 py-2 border border-[var(--mm-accent)]/60 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-xs shadow-2xl mm-radius text-xs"
          >
            <span
              data-testid="person-bulk-selected-count"
              className="font-mono-tabular font-semibold text-[var(--mm-accent)] whitespace-nowrap"
            >
              {selectedPhotoIds.size} selected
            </span>

            <button
              type="button"
              data-testid="person-bulk-select-all"
              onClick={() => {
                setSelectedPhotoIds(new Set(personAssets.map((a) => a.id)));
                setLastClickedPhotoIndex(personAssets.length - 1);
              }}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              {personAssetsTotalCount > personAssets.length ? 'Select All Loaded' : 'Select All'}
            </button>

            <button
              type="button"
              data-testid="person-bulk-clear"
              onClick={() => {
                setSelectedPhotoIds(new Set());
                setLastClickedPhotoIndex(null);
                setBulkCollectionOpen(false);
                setBulkPhotoFeedback(null);
              }}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              Clear
            </button>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            {onShareAssets && (
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-share-btn"
                onClick={() => handleSharePersonPhotos(Array.from(selectedPhotoIds))}
                className="inline-flex items-center gap-1 px-2.5 py-0.5 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Share2 className="w-3 h-3" />
                <span>Share</span>
              </button>
            )}

            <div className="relative">
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-add-collection-btn"
                onClick={() => void handleToggleBulkCollections()}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <FolderPlus className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Add to Collection</span>
              </button>
              {bulkCollectionOpen && (
                <div
                  data-testid="person-bulk-collection-popover"
                  className="absolute bottom-full left-0 mb-1.5 w-52 max-h-48 overflow-y-auto z-40 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1"
                >
                  {bulkCollectionsList.length === 0 ? (
                    <div className="px-3 py-2 text-[11px] text-[var(--mm-fg-muted)]">
                      No manual collections yet
                    </div>
                  ) : (
                    bulkCollectionsList.map((col) => (
                      <button
                        key={col.id}
                        type="button"
                        data-testid={`person-bulk-collection-option-${col.id}`}
                        onClick={() => void runBulkPhotoAddToCollection(col)}
                        className="w-full px-3 py-1.5 text-left text-xs hover:bg-[var(--mm-bg)] truncate"
                      >
                        {col.name}
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            <div className="flex items-center gap-0.5" role="group" aria-label="Bulk rate">
              {[0, 1, 2, 3, 4, 5].map((r) => (
                <button
                  key={r}
                  type="button"
                  disabled={bulkPhotoBusy}
                  data-testid={`person-bulk-rate-${r}`}
                  aria-label={r === 0 ? 'Clear rating for selected' : `Rate selected ${r} stars`}
                  onClick={() =>
                    void runBulkPhotoPatch(
                      { rating: r },
                      r === 0 ? 'Cleared rating' : `Rated ${r}★`,
                    )
                  }
                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[11px] font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-warning)] hover:text-[var(--mm-warning)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
                >
                  <span>{r}</span>
                  {r > 0 && <Star className="w-2.5 h-2.5 fill-current" />}
                </button>
              ))}
            </div>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            <div className="flex items-center gap-1" role="group" aria-label="Bulk flag">
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-flag-pick"
                onClick={() => void runBulkPhotoPatch({ flag: 'pick' }, 'Picked')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-success)]/50 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Check className="w-3 h-3" />
                <span>Pick</span>
              </button>
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-flag-reject"
                onClick={() => void runBulkPhotoPatch({ flag: 'reject' }, 'Rejected')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <X className="w-3 h-3" />
                <span>Reject</span>
              </button>
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-flag-none"
                onClick={() => void runBulkPhotoPatch({ flag: 'none' }, 'Unflagged')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Flag className="w-3 h-3" />
                <span>Unflag</span>
              </button>
            </div>

            {onCompareAssets && selectedPhotoIds.size >= 2 && selectedPhotoIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-compare-btn"
                onClick={() => {
                  const chosen = personAssets.filter((a) => selectedPhotoIds.has(a.id));
                  if (chosen.length >= 2) onCompareAssets(chosen);
                }}
                title="Compare selected photos side-by-side"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Columns2 className="w-3 h-3" />
                <span>Compare</span>
              </button>
            )}

            {onOpenCloudApproval && selectedPhotoIds.size >= 2 && selectedPhotoIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-pick-best-shot-btn"
                onClick={() => {
                  const chosen = personAssets.filter((a) => selectedPhotoIds.has(a.id));
                  if (chosen.length < 2) return;
                  onOpenCloudApproval({
                    operationType: 'cloud_burst_score',
                    assets: chosen,
                    bestShotContext: {
                      source: 'timeline',
                      onAssetsPatched: (ids, patch) => {
                        if (!patch.flag) return;
                        const idSet = new Set(ids);
                        setPersonAssets((prev) =>
                          prev.map((a) =>
                            idSet.has(a.id) ? { ...a, flag: patch.flag! } : a,
                          ),
                        );
                      },
                    },
                  });
                }}
                title="Ask Cloud AI to compare these selected photos and pick the best shot"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-amber-400/55 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Sparkles className="w-3 h-3" />
                <span>Pick Best Shot</span>
              </button>
            )}

            {onSetLocation && (
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-geotag-btn"
                onClick={() => {
                  const chosen = personAssets.filter((a) => selectedPhotoIds.has(a.id));
                  if (chosen.length > 0) onSetLocation(chosen);
                }}
                title="Set or recommend GPS location for selected photos"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Set Location</span>
              </button>
            )}

            {onEditDate && (
              <button
                type="button"
                disabled={bulkPhotoBusy}
                data-testid="person-bulk-edit-date-btn"
                onClick={() => {
                  const chosen = personAssets.filter((a) => selectedPhotoIds.has(a.id));
                  if (chosen.length > 0) onEditDate(chosen);
                }}
                title="Edit capture date & EXIF DateTimeOriginal for selected photos"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Edit Date</span>
              </button>
            )}

            <button
              type="button"
              disabled={bulkPhotoBusy}
              data-testid="person-bulk-export-xmp-btn"
              onClick={() => void runBulkPhotoExportXmp()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Export .xmp</span>
            </button>

            <button
              type="button"
              disabled={bulkPhotoBusy}
              data-testid="person-bulk-retag-btn"
              onClick={() => void runBulkPhotoRetag()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <RefreshCw className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Re-tag</span>
            </button>

            {bulkPhotoFeedback && (
              <span
                data-testid="person-bulk-feedback"
                className="text-[11px] text-[var(--mm-success)] font-medium whitespace-nowrap"
              >
                {bulkPhotoFeedback}
              </span>
            )}
          </div>
        )}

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
            <div className="flex items-center gap-1.5 font-mono-tabular text-[11px]">
              <span className="hidden sm:inline px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] rounded text-[var(--mm-fg)]">
                {overview.stats.named_people} Named
              </span>
              <span className="hidden sm:inline px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] rounded text-[var(--mm-fg-muted)]">
                {overview.stats.unnamed_clusters} Unnamed Groups
              </span>
              {(totalPendingSuggestions > 0 || showAllSuggestionsPanel) && (
                <button
                  type="button"
                  data-testid="toggle-all-suggestions-btn"
                  aria-pressed={showAllSuggestionsPanel}
                  onClick={() => setShowAllSuggestionsPanel((v) => !v)}
                  title={
                    showAllSuggestionsPanel
                      ? 'Close all suggestions review'
                      : 'Click to review all pending face suggestions'
                  }
                  className={`inline-flex items-center gap-1 px-2 py-0.5 border rounded cursor-pointer transition-colors ${
                    showAllSuggestionsPanel
                      ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/25 text-[var(--mm-warning)] ring-1 ring-[var(--mm-warning)]/50'
                      : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/22 hover:border-[var(--mm-warning)]'
                  }`}
                >
                  <Sparkles className="w-3 h-3 shrink-0" />
                  <span>{totalPendingSuggestions.toLocaleString()} Suggestions</span>
                </button>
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
            {/* All Suggestions Global Review Panel (toggled from header Suggestions pill) */}
            {showAllSuggestionsPanel && (() => {
              const validSelectedIds = selectedGlobalSuggestionIds.filter((id) =>
                allSuggestions.some((f) => f.id === id),
              );
              const selectedCount = validSelectedIds.length;
              const allLoadedSelected =
                allSuggestions.length > 0 && selectedCount === allSuggestions.length;
              const hasMoreAllSuggestions = allSuggestions.length < allSuggestionsTotalCount;
              const remainingAllSuggestions = Math.max(
                0,
                allSuggestionsTotalCount - allSuggestions.length,
              );
              const activePersonFilterSummary =
                allSuggestionsFilterPersonId !== null
                  ? allSuggestionsPeople.find(
                      (p) => p.person_id === allSuggestionsFilterPersonId,
                    ) ?? null
                  : null;
              const personCoverById = new Map<number, string | null>();
              for (const p of people) {
                personCoverById.set(p.id, p.cover_crop_url);
              }
              for (const sp of allSuggestionsPeople) {
                if (!personCoverById.has(sp.person_id)) {
                  personCoverById.set(sp.person_id, sp.cover_crop_url);
                }
              }

              return (
                <section
                  data-testid="all-suggestions-panel"
                  className="border border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/8 p-4 mm-radius space-y-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <Sparkles className="w-4 h-4 text-[var(--mm-warning)]" />
                      <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--mm-warning)]">
                        Review All Suggestions ({allSuggestionsTotalCount.toLocaleString()})
                      </h2>
                      {allSuggestionsTotalCount > allSuggestions.length && (
                        <span
                          data-testid="all-suggestions-progress"
                          className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                        >
                          Showing {allSuggestions.length.toLocaleString()} of{' '}
                          {allSuggestionsTotalCount.toLocaleString()}
                        </span>
                      )}
                      {selectedCount > 0 && (
                        <span
                          data-testid="all-suggestions-selected-count"
                          className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                        >
                          {selectedCount} selected
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                        <span>Sort:</span>
                        <select
                          aria-label="Sort all suggestions"
                          data-testid="all-suggestions-sort-select"
                          value={allSuggestionsSort}
                          onChange={(e) =>
                            setAllSuggestionsSort(e.target.value as SuggestionsSortOrder)
                          }
                          className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[var(--mm-fg)]"
                        >
                          <option value="confidence_desc">Highest confidence</option>
                          <option value="confidence_asc">Lowest confidence</option>
                          <option value="person">By person</option>
                        </select>
                      </label>

                      {activePersonFilterSummary && (
                        <button
                          type="button"
                          data-testid="all-suggestions-open-person-btn"
                          onClick={() => {
                            setSelectedPersonId(activePersonFilterSummary.person_id);
                            setDetailTab('photos');
                          }}
                          className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                        >
                          <span>Open {activePersonFilterSummary.name}</span>
                          <ExternalLink className="w-3 h-3 text-[var(--mm-accent)]" />
                        </button>
                      )}

                      <button
                        type="button"
                        data-testid="close-all-suggestions-btn"
                        onClick={() => setShowAllSuggestionsPanel(false)}
                        aria-label="Close all suggestions review"
                        className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>

                  {/* Person Filter Chips */}
                  {allSuggestionsPeople.length > 0 && (
                    <div
                      data-testid="all-suggestions-person-filters"
                      className="flex items-center gap-1.5 overflow-x-auto pb-1"
                    >
                      <button
                        type="button"
                        data-testid="all-suggestions-filter-all"
                        aria-pressed={allSuggestionsFilterPersonId === null}
                        onClick={() => setAllSuggestionsFilterPersonId(null)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-medium border mm-radius shrink-0 transition-colors ${
                          allSuggestionsFilterPersonId === null
                            ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/20 text-[var(--mm-warning)]'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                        }`}
                      >
                        <span>All</span>
                        <span className="font-mono-tabular text-[10px] opacity-85">
                          {allSuggestionsGlobalTotal.toLocaleString()}
                        </span>
                      </button>

                      {allSuggestionsPeople.map((sp) => {
                        const active = allSuggestionsFilterPersonId === sp.person_id;
                        return (
                          <button
                            key={sp.person_id}
                            type="button"
                            data-testid={`all-suggestions-filter-person-${sp.person_id}`}
                            aria-pressed={active}
                            onClick={() =>
                              setAllSuggestionsFilterPersonId(active ? null : sp.person_id)
                            }
                            className={`inline-flex items-center gap-1.5 pl-1.5 pr-2.5 py-0.5 text-[11px] font-medium border mm-radius shrink-0 transition-colors ${
                              active
                                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/70'
                            }`}
                          >
                            {sp.cover_crop_url ? (
                              <img
                                src={sp.cover_crop_url}
                                alt=""
                                loading="lazy"
                                decoding="async"
                                className="w-4 h-4 rounded-full object-cover shrink-0 border border-[var(--mm-border)]"
                              />
                            ) : (
                              <Users className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                            )}
                            <span className="max-w-[140px] truncate">{sp.name}</span>
                            <span className="font-mono-tabular text-[10px] text-[var(--mm-warning)]">
                              {sp.suggestion_count.toLocaleString()}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {/* Batch Selection Toolbar */}
                  {allSuggestions.length > 0 && (
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        Click a face to inspect full photo · Shift+click checkboxes for range select
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {!allLoadedSelected && (
                          <button
                            type="button"
                            data-testid="all-suggestions-select-all-btn"
                            disabled={busy !== null}
                            onClick={handleSelectAllLoadedGlobalSuggestions}
                            className="px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                          >
                            {hasMoreAllSuggestions
                              ? `Select Loaded (${allSuggestions.length})`
                              : `Select All (${allSuggestions.length})`}
                          </button>
                        )}
                        {selectedCount > 0 && (
                          <>
                            <button
                              type="button"
                              data-testid="all-suggestions-confirm-selected-btn"
                              disabled={busy !== null}
                              onClick={() =>
                                void runGlobalSuggestionBatchAction('confirm', validSelectedIds)
                              }
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
                            >
                              <Check className="w-3.5 h-3.5" />
                              <span>Confirm Selected ({selectedCount})</span>
                            </button>
                            <button
                              type="button"
                              data-testid="all-suggestions-reject-selected-btn"
                              disabled={busy !== null}
                              onClick={() =>
                                void runGlobalSuggestionBatchAction('reject', validSelectedIds)
                              }
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius disabled:opacity-50"
                            >
                              <X className="w-3.5 h-3.5" />
                              <span>Reject Selected ({selectedCount})</span>
                            </button>
                            <button
                              type="button"
                              data-testid="all-suggestions-clear-selection-btn"
                              disabled={busy !== null}
                              onClick={handleClearGlobalSuggestionSelection}
                              className="px-2 py-1 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                            >
                              Clear
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  )}

                  {loadingAllSuggestions && allSuggestions.length === 0 ? (
                    <div className="py-8 text-center text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
                      Loading pending face suggestions…
                    </div>
                  ) : allSuggestions.length === 0 ? (
                    <div
                      data-testid="all-suggestions-empty"
                      className="p-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius text-xs text-[var(--mm-fg-muted)] flex flex-wrap items-center justify-between gap-2"
                    >
                      <span>
                        {allSuggestionsFilterPersonId !== null && allSuggestionsGlobalTotal > 0
                          ? 'No remaining suggestions for this person.'
                          : 'All caught up — no pending face suggestions to review.'}
                      </span>
                      {allSuggestionsFilterPersonId !== null && allSuggestionsGlobalTotal > 0 && (
                        <button
                          type="button"
                          onClick={() => setAllSuggestionsFilterPersonId(null)}
                          className="px-2.5 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                        >
                          Show all remaining ({allSuggestionsGlobalTotal.toLocaleString()})
                        </button>
                      )}
                    </div>
                  ) : (
                    <>
                      <div
                        data-testid="all-suggestions-grid"
                        className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-7 xl:grid-cols-8 gap-2.5"
                      >
                        {allSuggestions.map((face, faceIdx) => {
                          const isSelected = selectedGlobalSuggestionIds.includes(face.id);
                          const suggestedName = face.suggested_person_name ?? 'Unknown';
                          const suggestedCoverUrl =
                            face.suggested_person_id !== null
                              ? (personCoverById.get(face.suggested_person_id) ?? null)
                              : null;
                          return (
                            <div
                              key={face.id}
                              data-testid={`global-suggestion-face-${face.id}`}
                              className={`border bg-[var(--mm-bg-elevated)] mm-radius overflow-hidden transition-colors flex flex-col ${
                                isSelected
                                  ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70'
                                  : 'border-[var(--mm-border)]'
                              }`}
                            >
                              <div className="relative aspect-square bg-[var(--mm-bg)]">
                                <button
                                  type="button"
                                  data-testid={`global-suggestion-thumb-${face.id}`}
                                  onClick={() =>
                                    openFaceContext(
                                      allSuggestions,
                                      faceIdx,
                                      activePersonFilterSummary
                                        ? `${activePersonFilterSummary.name} · Suggestions`
                                        : 'All Suggestions',
                                    )
                                  }
                                  title={`Click to view full photo in context (suggested: ${suggestedName})`}
                                  aria-label={`View photo in context for suggested face ${face.id} (${suggestedName})`}
                                  className="relative block w-full h-full bg-[var(--mm-bg)] cursor-pointer overflow-hidden hover:ring-2 hover:ring-inset hover:ring-[var(--mm-accent)] focus:outline-none focus:ring-2 focus:ring-inset focus:ring-[var(--mm-accent)] transition group"
                                >
                                  {face.crop_url ? (
                                    <img
                                      src={face.crop_url}
                                      alt={`Suggested ${suggestedName} face ${face.id}`}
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
                                    data-testid={`global-suggestion-checkbox-${face.id}`}
                                    aria-label={`Select suggestion ${face.id} for ${suggestedName}`}
                                    checked={isSelected}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      handleToggleGlobalSuggestionSelect(face.id, e.shiftKey);
                                    }}
                                    onChange={() => {}}
                                    className="w-4 h-4 accent-[var(--mm-accent)] cursor-pointer"
                                  />
                                </label>
                              </div>

                              {/* Suggested person reference strip */}
                              <button
                                type="button"
                                onClick={() => {
                                  if (face.suggested_person_id !== null) {
                                    setAllSuggestionsFilterPersonId(
                                      allSuggestionsFilterPersonId === face.suggested_person_id
                                        ? null
                                        : face.suggested_person_id,
                                    );
                                  }
                                }}
                                title={`Filter suggestions to ${suggestedName}`}
                                className="px-1.5 py-1 flex items-center gap-1.5 border-t border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 hover:bg-[var(--mm-bg)] text-left transition-colors min-w-0"
                              >
                                {suggestedCoverUrl ? (
                                  <img
                                    src={suggestedCoverUrl}
                                    alt=""
                                    loading="lazy"
                                    decoding="async"
                                    className="w-4 h-4 rounded-full object-cover shrink-0 border border-[var(--mm-border)]"
                                  />
                                ) : (
                                  <Users className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0" />
                                )}
                                <span className="text-[11px] font-medium truncate text-[var(--mm-fg)]">
                                  {suggestedName}
                                </span>
                              </button>

                              {/* Individual Confirm / Reject buttons */}
                              <div className="grid grid-cols-2 divide-x divide-[var(--mm-border)] border-t border-[var(--mm-border)]">
                                <button
                                  type="button"
                                  data-testid={`global-suggestion-confirm-${face.id}`}
                                  disabled={busy !== null}
                                  onClick={() =>
                                    void runGlobalSuggestionBatchAction('confirm', [face.id])
                                  }
                                  aria-label={`Confirm ${suggestedName} suggestion ${face.id}`}
                                  title={`Confirm as ${suggestedName}`}
                                  className="py-1.5 flex items-center justify-center text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15 disabled:opacity-50"
                                >
                                  <Check className="w-3.5 h-3.5" />
                                </button>
                                <button
                                  type="button"
                                  data-testid={`global-suggestion-reject-${face.id}`}
                                  disabled={busy !== null}
                                  onClick={() =>
                                    void runGlobalSuggestionBatchAction('reject', [face.id])
                                  }
                                  aria-label={`Reject ${suggestedName} suggestion ${face.id}`}
                                  title={`Not ${suggestedName} (won't suggest again)`}
                                  className="py-1.5 flex items-center justify-center text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 disabled:opacity-50"
                                >
                                  <X className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>

                      {hasMoreAllSuggestions && (
                        <div className="flex justify-center pt-1">
                          <button
                            type="button"
                            disabled={loadingMoreAllSuggestions}
                            data-testid="load-more-all-suggestions-btn"
                            onClick={() =>
                              void loadAllSuggestions({
                                append: true,
                                offset: allSuggestions.length,
                              })
                            }
                            className="px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
                          >
                            {loadingMoreAllSuggestions
                              ? 'Loading…'
                              : `Load More Suggestions (${Math.min(ALL_SUGGESTIONS_PAGE_SIZE, remainingAllSuggestions)} of ${remainingAllSuggestions.toLocaleString()} remaining)`}
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </section>
              );
            })()}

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

                          {/* Unified Smart Combobox: Name New or Assign Existing right from Hidden Groups */}
                          <div className="flex flex-wrap items-center gap-2 text-xs">
                            <SmartPersonCombobox
                              people={people}
                              value={clusterNameDrafts[cluster.id] ?? ''}
                              ariaLabel={`Name hidden cluster ${cluster.id}`}
                              testId={`hidden-cluster-combobox-${cluster.id}`}
                              entityType={
                                clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'
                              }
                              placeholder={
                                (clusterEntityDrafts[cluster.id] ?? cluster.entity_type) === 'pet'
                                  ? 'Name new or assign existing pet…'
                                  : 'Name new or assign existing person…'
                              }
                              disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                              inputClassName="bg-[var(--mm-bg-elevated)]"
                              leadingControl={
                                <select
                                  aria-label={`Type for hidden cluster ${cluster.id}`}
                                  value={
                                    clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'
                                  }
                                  onChange={(e) =>
                                    setClusterEntityDrafts((prev) => ({
                                      ...prev,
                                      [cluster.id]: e.target.value as EntityType,
                                    }))
                                  }
                                  className="h-7 px-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px] shrink-0"
                                >
                                  <option value="person">Person</option>
                                  <option value="pet">Pet</option>
                                </select>
                              }
                              onChange={(nextText) =>
                                setClusterNameDrafts((prev) => ({
                                  ...prev,
                                  [cluster.id]: nextText,
                                }))
                              }
                              onSelectExisting={(person) =>
                                void handleAssignClusterToExisting(cluster, {
                                  fromHidden: true,
                                  targetPersonId: person.id,
                                  fromCombobox: true,
                                })
                              }
                              onCreateNew={(name) =>
                                void handleNameCluster(cluster, {
                                  fromHidden: true,
                                  nameOverride: name,
                                })
                              }
                            />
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

                {validSelectedClusterIds.length > 0 && (() => {
                  const selectedIdSet = new Set(validSelectedClusterIds);
                  const selectedTotalFaces = clusters
                    .filter((c) => selectedIdSet.has(c.id))
                    .reduce((acc, c) => acc + c.face_count, 0);
                  return (
                    <div
                      data-testid="batch-clusters-bar"
                      className="w-full flex flex-wrap items-center justify-between gap-2.5 px-3 py-2 border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/12 mm-radius text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold font-mono-tabular text-[var(--mm-accent)]">
                          {validSelectedClusterIds.length} selected
                        </span>
                        <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          ({selectedTotalFaces.toLocaleString()} faces)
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
                            {visibleClusters.length === clusters.length
                              ? `Select All (${visibleClusters.length})`
                              : `Select Visible (${visibleClusters.length})`}
                          </button>
                        )}
                      </div>

                      <div
                        data-testid="batch-merge-assign-controls"
                        className="flex flex-wrap items-center gap-2 flex-1 min-w-[280px] max-w-xl"
                      >
                        <SmartPersonCombobox
                          people={people}
                          value={batchAssignDraft}
                          ariaLabel="Merge or assign selected groups to person"
                          testId="batch-clusters-combobox"
                          submitTestId="batch-merge-assign-submit-btn"
                          submitLabel="Merge / Assign Selected Groups"
                          entityType={batchEntityType}
                          placeholder="Assign to existing or type new name…"
                          disabled={busy !== null}
                          leadingControl={
                            <select
                              aria-label="Type for selected groups"
                              data-testid="batch-clusters-entity-type"
                              value={batchEntityType}
                              onChange={(e) => {
                                setBatchEntityType(e.target.value as EntityType);
                                setBatchEntityExplicit(true);
                              }}
                              className="h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px] shrink-0"
                            >
                              <option value="person">Person</option>
                              <option value="pet">Pet</option>
                            </select>
                          }
                          onChange={setBatchAssignDraft}
                          onSelectExisting={(person) =>
                            void handleBatchAssignOrMergeClusters({ kind: 'existing', person })
                          }
                          onCreateNew={(name) =>
                            void handleBatchAssignOrMergeClusters({ kind: 'create', name })
                          }
                        />
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          data-testid="hide-selected-clusters-btn"
                          disabled={busy !== null}
                          onClick={() => void handleBatchIgnoreClusters()}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius disabled:opacity-50"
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
                            setBatchAssignDraft('');
                            lastSelectedClusterIdRef.current = null;
                          }}
                          className="px-2 py-1 text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          Clear
                        </button>
                      </div>
                    </div>
                  );
                })()}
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
                              aria-label={`Select group ${cluster.id} for batch actions`}
                              title="Select group for batch merge, assign, or hide (Shift+click for range)"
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

                        {/* Unified Smart Combobox: Name New or Assign Existing */}
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <SmartPersonCombobox
                            people={people}
                            value={clusterNameDrafts[cluster.id] ?? ''}
                            ariaLabel={`Name cluster ${cluster.id}`}
                            testId={`cluster-combobox-${cluster.id}`}
                            entityType={
                              clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'
                            }
                            placeholder={
                              (clusterEntityDrafts[cluster.id] ?? cluster.entity_type) === 'pet'
                                ? 'Name new or assign existing pet…'
                                : 'Name new or assign existing person…'
                            }
                            disabled={busy !== null || pendingClusterIds.includes(cluster.id)}
                            leadingControl={
                              <select
                                aria-label={`Type for cluster ${cluster.id}`}
                                data-testid={`cluster-entity-type-${cluster.id}`}
                                value={
                                  clusterEntityDrafts[cluster.id] ?? cluster.entity_type ?? 'person'
                                }
                                onChange={(e) =>
                                  setClusterEntityDrafts((prev) => ({
                                    ...prev,
                                    [cluster.id]: e.target.value as EntityType,
                                  }))
                                }
                                className="h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px] shrink-0"
                              >
                                <option value="person">Person</option>
                                <option value="pet">Pet</option>
                              </select>
                            }
                            onChange={(nextText) =>
                              setClusterNameDrafts((prev) => ({
                                ...prev,
                                [cluster.id]: nextText,
                              }))
                            }
                            onSelectExisting={(person) =>
                              void handleAssignClusterToExisting(cluster, {
                                targetPersonId: person.id,
                                fromCombobox: true,
                              })
                            }
                            onCreateNew={(name) =>
                              void handleNameCluster(cluster, { nameOverride: name })
                            }
                          />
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
