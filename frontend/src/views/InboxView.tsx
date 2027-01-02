import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Calendar,
  Check,
  CheckCircle2,
  ChevronDown,
  Columns2,
  Copy,
  Edit3,
  Eye,
  EyeOff,
  Film,
  Flag,
  FolderCheck,
  FolderInput,
  FolderOpen,
  FolderPlus,
  Inbox,
  Loader2,
  MapPin,
  Maximize2,
  RefreshCw,
  Share2,
  SlidersHorizontal,
  Sparkles,
  Star,
  Trash2,
  Users,
  Wand2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  fileInboxItems,
  type FolderSuggestion,
  getInboxItems,
  ignoreInboxItems,
  type InboxEventGroup,
  type InboxIndexedSummary,
  type InboxItem,
  type InboxLibrary,
  inboxThumbUrl,
  suggestInboxFolders,
  trashInboxItems,
  unignoreInboxItems,
  upsertInboxLibrary,
} from '../api/inbox';
import type { AssetSummary } from '../api/types';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { CompareSelectedModal } from '../components/CompareSelectedModal';
import { deriveFolderName, FolderPickerModal } from '../components/FolderPickerModal';
import {
  LibraryFolderPickerModal,
  type SuggestedFolderOption,
} from '../components/LibraryFolderPickerModal';

export interface InboxViewProps {
  onOpenAsset: (asset: AssetSummary, list: AssetSummary[]) => void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onLibraryChanged?: () => void;
  refreshSignal?: number;
}

interface ToastNotice {
  id: number;
  tone: 'success' | 'warning' | 'error';
  message: string;
}

interface GroupSuggestionSummary {
  suggested_folder: string;
  is_new_folder: boolean;
  confidence: number;
  reason: string;
  alternatives: FolderSuggestion['alternatives'];
}

type LibraryPickerTarget =
  | { kind: 'group'; group: InboxEventGroup }
  | { kind: 'photo'; item: InboxItem; groupId: string }
  | { kind: 'selected'; assetIds: number[] };

const PAGE_LIMIT = 120;
const IMMEDIATE_TRASH_STORAGE_KEY = 'mm_inbox_immediate_trash';

function readImmediateTrashPref(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return false;
    return window.localStorage.getItem(IMMEDIATE_TRASH_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function writeImmediateTrashPref(enabled: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(IMMEDIATE_TRASH_STORAGE_KEY, String(enabled));
    }
  } catch {
    // ignore storage quota/privacy errors
  }
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function normalizeFolderInput(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '');
}

function formatDuration(sec?: number | null): string {
  if (sec === undefined || sec === null || !Number.isFinite(sec)) return 'VIDEO';
  const total = Math.max(0, Math.round(sec));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

function placeholderBg(color: string | null): string {
  if (color && /^#[0-9a-fA-F]{3,8}$/.test(color.trim())) {
    return color.trim();
  }
  return 'var(--mm-bg-elevated)';
}

function summarizeGroupSuggestion(
  group: InboxEventGroup,
  suggestionsByAssetId: Record<number, FolderSuggestion>,
): GroupSuggestionSummary | null {
  const counts = new Map<
    string,
    { count: number; totalConfidence: number; sample: FolderSuggestion }
  >();

  for (const item of group.items) {
    const suggestion = suggestionsByAssetId[item.asset.id];
    if (!suggestion) continue;
    const key = suggestion.suggested_folder;
    const existing = counts.get(key);
    if (existing) {
      existing.count += 1;
      existing.totalConfidence += suggestion.confidence;
    } else {
      counts.set(key, {
        count: 1,
        totalConfidence: suggestion.confidence,
        sample: suggestion,
      });
    }
  }

  let best: { count: number; totalConfidence: number; sample: FolderSuggestion } | null = null;
  for (const entry of counts.values()) {
    if (
      !best ||
      entry.count > best.count ||
      (entry.count === best.count && entry.totalConfidence > best.totalConfidence)
    ) {
      best = entry;
    }
  }

  if (!best) return null;

  return {
    suggested_folder: best.sample.suggested_folder,
    is_new_folder: best.sample.is_new_folder,
    confidence: best.totalConfidence / best.count,
    reason: best.sample.reason,
    alternatives: best.sample.alternatives ?? [],
  };
}

function removeAssetsFromGroups(
  groups: InboxEventGroup[],
  removedIds: Set<number>,
): InboxEventGroup[] {
  const next: InboxEventGroup[] = [];
  for (const group of groups) {
    const remaining = group.items.filter((item) => !removedIds.has(item.asset.id));
    if (remaining.length > 0) {
      next.push({
        ...group,
        item_count: remaining.length,
        items: remaining,
      });
    }
  }
  return next;
}

export function InboxView({
  onOpenAsset,
  onShareAssets,
  onSetLocation,
  onOpenCloudApproval,
  onLibraryChanged,
  refreshSignal = 0,
}: InboxViewProps) {
  const [inboxLibraries, setInboxLibraries] = useState<InboxLibrary[]>([]);
  const [mainLibraries, setMainLibraries] = useState<InboxLibrary[]>([]);
  const [activeInboxId, setActiveInboxId] = useState<number | null>(null);
  const [targetMainId, setTargetMainId] = useState<number | null>(null);

  const [groups, setGroups] = useState<InboxEventGroup[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [ignoredCount, setIgnoredCount] = useState(0);
  const [showIgnored, setShowIgnored] = useState(false);
  const [ignoringBusy, setIgnoringBusy] = useState(false);
  const [indexedSummary, setIndexedSummary] = useState<InboxIndexedSummary>({
    total: 0,
    thumbs_done: 0,
    exif_done: 0,
    faces_done: 0,
    vlm_done: 0,
    duplicates_in_main: 0,
  });
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState<number | null>(null);

  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Add inbox folder state
  const [pickingFolder, setPickingFolder] = useState(false);
  const [addingFolder, setAddingFolder] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);

  // Header actions
  const [scanningInbox, setScanningInbox] = useState(false);
  const [suggesting, setSuggesting] = useState(false);
  const [duplicatesOnly, setDuplicatesOnly] = useState(false);

  // Suggestions & folder overrides
  const [existingFolders, setExistingFolders] = useState<string[]>([]);
  const [suggestionsByAssetId, setSuggestionsByAssetId] = useState<
    Record<number, FolderSuggestion>
  >({});
  const [groupOverrideDrafts, setGroupOverrideDrafts] = useState<Record<string, string>>({});
  const [newFolderPaths, setNewFolderPaths] = useState<Set<string>>(() => new Set());
  const [libraryPickerTarget, setLibraryPickerTarget] = useState<LibraryPickerTarget | null>(null);

  // Staging & selection state
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const lastClickedAssetIdRef = useRef<number | null>(null);
  const [stagedFileFolders, setStagedFileFolders] = useState<Record<number, string>>({});
  const [stagedTrashIds, setStagedTrashIds] = useState<Set<number>>(() => new Set());
  const [compareAssets, setCompareAssets] = useState<AssetSummary[] | null>(null);

  // Bottom bar execution state
  const [immediateTrash, setImmediateTrash] = useState<boolean>(() => readImmediateTrashPref());
  const [normalizeFilenames, setNormalizeFilenames] = useState(false);
  const [filingBusy, setFilingBusy] = useState(false);
  const [confirmTrashOpen, setConfirmTrashOpen] = useState(false);
  const [trashingBusy, setTrashingBusy] = useState(false);

  const handleToggleImmediateTrash = useCallback((checked: boolean) => {
    setImmediateTrash(checked);
    writeImmediateTrashPref(checked);
  }, []);

  // Toast notice
  const [toast, setToast] = useState<ToastNotice | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const showToast = useCallback((tone: ToastNotice['tone'], message: string) => {
    setToast({ id: Date.now(), tone, message });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 5000);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
      abortRef.current?.abort();
    };
  }, []);

  const loadInbox = useCallback(
    async (
      opts: {
        libraryId?: number | null;
        offset?: number;
        append?: boolean;
        showIgnoredOverride?: boolean;
      } = {},
    ) => {
      const {
        libraryId = activeInboxId,
        offset = 0,
        append = false,
        showIgnoredOverride = showIgnored,
      } = opts;
      if (!append) {
        abortRef.current?.abort();
      }
      const controller = new AbortController();
      abortRef.current = controller;

      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
        setErrorMessage(null);
      }

      try {
        const res = await getInboxItems(
          {
            library_id: libraryId,
            limit: PAGE_LIMIT,
            offset,
            show_ignored: showIgnoredOverride,
          },
          controller.signal,
        );
        if (controller.signal.aborted) return;

        setInboxLibraries(res.inbox_libraries ?? []);
        setMainLibraries(res.main_libraries ?? []);
        setTotalItems(res.total_items ?? 0);
        setIgnoredCount(res.ignored_count ?? 0);
        setIndexedSummary(
          res.indexed_summary ?? {
            total: 0,
            thumbs_done: 0,
            exif_done: 0,
            faces_done: 0,
            vlm_done: 0,
            duplicates_in_main: 0,
          },
        );
        setHasMore(Boolean(res.has_more));
        setNextOffset(res.next_offset ?? null);

        setActiveInboxId((prev) => {
          if (libraryId !== null && res.inbox_libraries.some((lib) => lib.id === libraryId)) {
            return libraryId;
          }
          if (prev !== null && res.inbox_libraries.some((lib) => lib.id === prev)) {
            return prev;
          }
          return res.inbox_libraries[0]?.id ?? null;
        });

        setTargetMainId((prev) => {
          if (prev !== null && res.main_libraries.some((lib) => lib.id === prev)) {
            return prev;
          }
          return res.main_libraries[0]?.id ?? null;
        });

        if (append) {
          setGroups((prev) => {
            const byId = new Map<string, InboxEventGroup>();
            for (const g of prev) {
              byId.set(g.group_id, { ...g, items: [...g.items] });
            }
            for (const incoming of res.groups ?? []) {
              const existing = byId.get(incoming.group_id);
              if (existing) {
                const seen = new Set(existing.items.map((item) => item.asset.id));
                for (const item of incoming.items) {
                  if (!seen.has(item.asset.id)) {
                    existing.items.push(item);
                  }
                }
                existing.item_count = existing.items.length;
              } else {
                byId.set(incoming.group_id, incoming);
              }
            }
            return Array.from(byId.values());
          });
        } else {
          setGroups(res.groups ?? []);
        }
      } catch (err) {
        if (isAbortError(err)) return;
        setErrorMessage(
          err instanceof Error ? err.message : 'Failed to load Phone Inbox items.',
        );
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [activeInboxId, showIgnored],
  );

  const handleToggleShowIgnored = useCallback(() => {
    const next = !showIgnored;
    setShowIgnored(next);
    setSelectedIds(new Set());
    void loadInbox({ libraryId: activeInboxId, offset: 0, append: false, showIgnoredOverride: next });
  }, [activeInboxId, loadInbox, showIgnored]);

  const handleIgnoreOrRestoreAssets = useCallback(
    async (assetIds: number[], restore: boolean) => {
      if (assetIds.length === 0 || ignoringBusy) return;
      setIgnoringBusy(true);
      try {
        const res = restore
          ? await unignoreInboxItems({ asset_ids: assetIds })
          : await ignoreInboxItems({ asset_ids: assetIds });
        const removedSet = new Set(assetIds);
        setGroups((prev) =>
          prev
            .map((g) => {
              const rem = g.items.filter((item) => !removedSet.has(item.asset.id));
              return { ...g, items: rem, item_count: rem.length };
            })
            .filter((g) => g.items.length > 0),
        );
        setTotalItems((prev) => Math.max(0, prev - res.count));
        setIgnoredCount(res.ignored_count);
        setSelectedIds((prev) => {
          const next = new Set(prev);
          for (const id of assetIds) next.delete(id);
          return next;
        });
        setStagedFileFolders((prev) => {
          const next = { ...prev };
          for (const id of assetIds) delete next[id];
          return next;
        });
        setStagedTrashIds((prev) => {
          const next = new Set(prev);
          for (const id of assetIds) next.delete(id);
          return next;
        });
        showToast(
          'success',
          restore
            ? `Restored ${res.count} ${res.count === 1 ? 'item' : 'items'} back to Phone Inbox.`
            : `Ignored ${res.count} ${res.count === 1 ? 'item' : 'items'} (view anytime in Ignored).`,
        );
        onLibraryChanged?.();
      } catch (err) {
        showToast(
          'error',
          err instanceof Error
            ? err.message
            : restore
              ? 'Failed to restore ignored items.'
              : 'Failed to ignore inbox items.',
        );
      } finally {
        setIgnoringBusy(false);
      }
    },
    [ignoringBusy, onLibraryChanged, showToast],
  );

  useEffect(() => {
    void loadInbox({ libraryId: activeInboxId, offset: 0, append: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (refreshSignal <= 0) return;
    void loadInbox({ libraryId: activeInboxId, offset: 0, append: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshSignal]);

  const visibleGroups = useMemo(() => {
    if (!duplicatesOnly) return groups;
    const filtered: InboxEventGroup[] = [];
    for (const group of groups) {
      const dupItems = group.items.filter((item) => item.duplicate_in_main !== null);
      if (dupItems.length > 0) {
        filtered.push({
          ...group,
          item_count: dupItems.length,
          items: dupItems,
        });
      }
    }
    return filtered;
  }, [duplicatesOnly, groups]);

  const allFlatItems = useMemo<InboxItem[]>(
    () => visibleGroups.flatMap((group) => group.items),
    [visibleGroups],
  );

  const allFlatAssets = useMemo<AssetSummary[]>(
    () => allFlatItems.map((item) => item.asset),
    [allFlatItems],
  );

  const allLoadedAssetIds = useMemo<number[]>(
    () => groups.flatMap((group) => group.items.map((item) => item.asset.id)),
    [groups],
  );

  const itemByAssetId = useMemo(() => {
    const map = new Map<number, { item: InboxItem; groupId: string }>();
    for (const group of groups) {
      for (const item of group.items) {
        map.set(item.asset.id, { item, groupId: group.group_id });
      }
    }
    return map;
  }, [groups]);

  const activeInbox = useMemo(
    () => inboxLibraries.find((lib) => lib.id === activeInboxId) ?? inboxLibraries[0] ?? null,
    [activeInboxId, inboxLibraries],
  );

  const targetMainLibrary = useMemo(
    () => mainLibraries.find((lib) => lib.id === targetMainId) ?? mainLibraries[0] ?? null,
    [mainLibraries, targetMainId],
  );

  const stagedFileEntries = useMemo(
    () => Object.entries(stagedFileFolders).map(([id, folder]) => [Number(id), folder] as const),
    [stagedFileFolders],
  );
  const readyToFileCount = stagedFileEntries.length;
  const stagedTrashCount = stagedTrashIds.size;

  const selectedAssets = useMemo(
    () =>
      allFlatItems
        .filter((item) => selectedIds.has(item.asset.id))
        .map((item) => item.asset),
    [allFlatItems, selectedIds],
  );

  const selectedGroupCount = useMemo(() => {
    const groupIds = new Set<string>();
    for (const id of selectedIds) {
      const info = itemByAssetId.get(id);
      if (info) groupIds.add(info.groupId);
    }
    return groupIds.size;
  }, [itemByAssetId, selectedIds]);

  // Clear selection on Escape when no inbox modal is open
  useEffect(() => {
    if (
      selectedIds.size === 0 ||
      compareAssets !== null ||
      libraryPickerTarget !== null ||
      folderPickerOpen
    ) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSelectedIds(new Set());
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [compareAssets, folderPickerOpen, libraryPickerTarget, selectedIds.size]);

  // Reset inline trash confirmation whenever stagedTrashCount drops to 0
  useEffect(() => {
    if (stagedTrashCount === 0 && confirmTrashOpen) {
      setConfirmTrashOpen(false);
    }
  }, [confirmTrashOpen, stagedTrashCount]);

  // Add Inbox Folder (native picker -> FolderPickerModal fallback)
  const registerInboxFolder = useCallback(
    async (selectedPath: string, suggestedName?: string | null) => {
      const cleanedPath = selectedPath.trim();
      if (!cleanedPath) return;
      const derivedName =
        suggestedName?.trim() || deriveFolderName(cleanedPath) || 'Phone Inbox';
      setAddingFolder(true);
      try {
        const created = await upsertInboxLibrary({
          root_path: cleanedPath,
          name: derivedName,
          role: 'inbox',
          auto_scan: true,
        });
        setActiveInboxId(created.id);
        showToast(
          'success',
          `Added "${created.name}" as Phone Inbox and queued first-class indexing.`,
        );
        onLibraryChanged?.();
        await loadInbox({ libraryId: created.id, offset: 0, append: false });
      } catch (err) {
        showToast(
          'error',
          `Could not add inbox folder: ${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setAddingFolder(false);
      }
    },
    [loadInbox, onLibraryChanged, showToast],
  );

  const handleChooseInboxFolder = useCallback(async () => {
    setPickingFolder(true);
    try {
      const res = await apiClient.pickDirectory({
        title: 'Choose Phone Inbox Folder',
      });
      if (res.status === 'selected' && res.path) {
        await registerInboxFolder(res.path, res.suggested_name);
      } else if (res.status === 'unavailable') {
        setFolderPickerOpen(true);
      }
    } catch {
      setFolderPickerOpen(true);
    } finally {
      setPickingFolder(false);
    }
  }, [registerInboxFolder]);

  const handleSwitchInboxLibrary = useCallback(
    (nextLibId: number) => {
      setActiveInboxId(nextLibId);
      setSelectedIds(new Set());
      setStagedFileFolders({});
      setStagedTrashIds(new Set());
      setSuggestionsByAssetId({});
      setGroupOverrideDrafts({});
      setNewFolderPaths(new Set());
      setLibraryPickerTarget(null);
      setCompareAssets(null);
      setConfirmTrashOpen(false);
      void loadInbox({ libraryId: nextLibId, offset: 0, append: false });
    },
    [loadInbox],
  );

  const handleRescanInbox = useCallback(async () => {
    if (!activeInbox) return;
    setScanningInbox(true);
    try {
      await apiClient.scanLibrary(activeInbox.id);
      showToast('success', `Rescan queued for "${activeInbox.name}".`);
      await loadInbox({ libraryId: activeInbox.id, offset: 0, append: false });
    } catch (err) {
      showToast(
        'error',
        `Rescan failed: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setScanningInbox(false);
    }
  }, [activeInbox, loadInbox, showToast]);

  const handleAutoSuggestFolders = useCallback(async () => {
    if (allLoadedAssetIds.length === 0) return;
    setSuggesting(true);
    try {
      const res = await suggestInboxFolders({
        asset_ids: allLoadedAssetIds,
        target_library_id: targetMainLibrary?.id ?? null,
      });
      if (res.target_library_id) {
        setTargetMainId(res.target_library_id);
      }
      setExistingFolders(res.existing_folders ?? []);
      const nextMap: Record<number, FolderSuggestion> = {};
      const nextNewFolders = new Set<string>();
      for (const suggestion of res.suggestions ?? []) {
        nextMap[suggestion.asset_id] = suggestion;
        if (suggestion.is_new_folder && suggestion.suggested_folder) {
          nextNewFolders.add(normalizeFolderInput(suggestion.suggested_folder));
        }
        for (const alt of suggestion.alternatives ?? []) {
          if (alt.is_new_folder && alt.folder) {
            nextNewFolders.add(normalizeFolderInput(alt.folder));
          }
        }
      }
      setSuggestionsByAssetId(nextMap);
      setNewFolderPaths((prev) => {
        const merged = new Set(prev);
        for (const folder of res.existing_folders ?? []) {
          merged.delete(normalizeFolderInput(folder));
        }
        for (const folder of nextNewFolders) {
          merged.add(folder);
        }
        return merged;
      });

      // Seed group override drafts with the consensus folder so editing is 1 click away
      setGroupOverrideDrafts((prev) => {
        const updated = { ...prev };
        for (const group of groups) {
          const consensus = summarizeGroupSuggestion(group, nextMap);
          if (consensus && !(group.group_id in updated)) {
            updated[group.group_id] = consensus.suggested_folder;
          }
        }
        return updated;
      });

      showToast(
        'success',
        `Generated smart folder suggestions for ${res.suggestions.length} photo${res.suggestions.length === 1 ? '' : 's'}.`,
      );
    } catch (err) {
      showToast(
        'error',
        `Could not suggest folders: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setSuggesting(false);
    }
  }, [allLoadedAssetIds, groups, showToast, targetMainLibrary?.id]);

  // Selection with Shift+click range select
  const handleToggleSelectAsset = useCallback(
    (assetId: number, shiftKey: boolean) => {
      const orderedIds = allFlatItems.map((item) => item.asset.id);
      const anchorId = lastClickedAssetIdRef.current;
      lastClickedAssetIdRef.current = assetId;
      setSelectedIds((prev) => {
        const next = new Set(prev);
        if (shiftKey && anchorId !== null) {
          const startIdx = orderedIds.indexOf(anchorId);
          const endIdx = orderedIds.indexOf(assetId);
          if (startIdx !== -1 && endIdx !== -1) {
            const [lo, hi] = startIdx < endIdx ? [startIdx, endIdx] : [endIdx, startIdx];
            for (let i = lo; i <= hi; i += 1) {
              const id = orderedIds[i];
              if (id !== undefined) {
                next.add(id);
              }
            }
            return next;
          }
        }
        if (next.has(assetId)) {
          next.delete(assetId);
        } else {
          next.add(assetId);
        }
        return next;
      });
    },
    [allFlatItems],
  );

  const handleToggleSelectGroup = useCallback((group: InboxEventGroup) => {
    const ids = group.items.map((item) => item.asset.id);
    setSelectedIds((prev) => {
      const allSelected = ids.length > 0 && ids.every((id) => prev.has(id));
      const next = new Set(prev);
      if (allSelected) {
        for (const id of ids) next.delete(id);
      } else {
        for (const id of ids) next.add(id);
      }
      return next;
    });
  }, []);

  // Staging helpers
  const stageAssetsForFiling = useCallback(
    (entries: Array<{ assetId: number; folder: string }>) => {
      const valid = entries.map(({ assetId, folder }) => ({
        assetId,
        folder: normalizeFolderInput(folder),
      }));
      if (valid.length === 0) return;

      setStagedFileFolders((prev) => {
        const next = { ...prev };
        for (const { assetId, folder } of valid) {
          next[assetId] = folder;
        }
        return next;
      });
      setStagedTrashIds((prev) => {
        const next = new Set(prev);
        for (const { assetId } of valid) {
          next.delete(assetId);
        }
        return next;
      });
    },
    [],
  );

  const unstageAssetFromFiling = useCallback((assetId: number) => {
    setStagedFileFolders((prev) => {
      if (!(assetId in prev)) return prev;
      const next = { ...prev };
      delete next[assetId];
      return next;
    });
  }, []);

  const stageAssetsForTrash = useCallback((assetIds: number[]) => {
    if (assetIds.length === 0) return;
    setStagedTrashIds((prev) => {
      const next = new Set(prev);
      for (const id of assetIds) next.add(id);
      return next;
    });
    setStagedFileFolders((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const id of assetIds) {
        if (id in next) {
          delete next[id];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, []);

  const executeTrashIds = useCallback(
    async (ids: number[], immediateMode: boolean) => {
      if (ids.length === 0 || trashingBusy) return;
      setTrashingBusy(true);
      try {
        const res = await trashInboxItems({
          asset_ids: ids,
          confirm: true,
        });
        const trashedIds = new Set(
          res.results.filter((r) => r.status === 'trashed').map((r) => r.asset_id),
        );
        if (trashedIds.size > 0) {
          setGroups((prev) => removeAssetsFromGroups(prev, trashedIds));
          setTotalItems((prev) => Math.max(0, prev - trashedIds.size));
          setIndexedSummary((prev) => ({
            ...prev,
            total: Math.max(0, prev.total - trashedIds.size),
          }));
          setStagedTrashIds((prev) => {
            const next = new Set(prev);
            for (const id of trashedIds) next.delete(id);
            return next;
          });
          setStagedFileFolders((prev) => {
            const next = { ...prev };
            let changed = false;
            for (const id of trashedIds) {
              if (id in next) {
                delete next[id];
                changed = true;
              }
            }
            return changed ? next : prev;
          });
          setSelectedIds((prev) => {
            const next = new Set(prev);
            for (const id of trashedIds) next.delete(id);
            return next;
          });
          onLibraryChanged?.();
        }
        setConfirmTrashOpen(false);
        if (res.failed_count > 0) {
          const firstErr = res.results.find((r) => r.status === 'failed')?.error;
          showToast(
            'warning',
            `Moved ${res.trashed_count} photo${res.trashed_count === 1 ? '' : 's'} to ${immediateMode ? 'OS Trash' : 'Trash'}; ${res.failed_count} failed${firstErr ? ` (${firstErr})` : ''}.`,
          );
        } else {
          showToast(
            'success',
            immediateMode
              ? `Moved ${res.trashed_count} photo${res.trashed_count === 1 ? '' : 's'} to OS Trash.`
              : `Moved ${res.trashed_count} photo${res.trashed_count === 1 ? '' : 's'} safely to Trash.`,
          );
        }
      } catch (err) {
        showToast(
          'error',
          `Move to Trash failed: ${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setTrashingBusy(false);
      }
    },
    [onLibraryChanged, showToast, trashingBusy],
  );

  const toggleAssetTrashStaging = useCallback(
    (assetId: number) => {
      if (immediateTrash) {
        void executeTrashIds([assetId], true);
        return;
      }
      if (stagedTrashIds.has(assetId)) {
        setStagedTrashIds((prev) => {
          const next = new Set(prev);
          next.delete(assetId);
          return next;
        });
      } else {
        stageAssetsForTrash([assetId]);
      }
    },
    [executeTrashIds, immediateTrash, stageAssetsForTrash, stagedTrashIds],
  );

  const handleClearAllStaged = useCallback(() => {
    setStagedFileFolders({});
    setStagedTrashIds(new Set());
    setConfirmTrashOpen(false);
    showToast('success', 'Cleared all staged filing and trash decisions.');
  }, [showToast]);

  const handleAcceptGroupSuggestion = useCallback(
    (group: InboxEventGroup, consensus: GroupSuggestionSummary) => {
      const entries: Array<{ assetId: number; folder: string }> = [];
      for (const item of group.items) {
        if (stagedTrashIds.has(item.asset.id)) continue;
        const perPhoto = suggestionsByAssetId[item.asset.id]?.suggested_folder;
        entries.push({
          assetId: item.asset.id,
          folder: perPhoto || consensus.suggested_folder,
        });
      }
      stageAssetsForFiling(entries);
      setGroupOverrideDrafts((prev) => ({
        ...prev,
        [group.group_id]: consensus.suggested_folder,
      }));
    },
    [stageAssetsForFiling, stagedTrashIds, suggestionsByAssetId],
  );

  const handleApplyFolderToGroup = useCallback(
    (group: InboxEventGroup, rawFolder: string | undefined) => {
      if (rawFolder === undefined) {
        showToast('warning', 'Choose a destination folder first.');
        return;
      }
      const cleaned = normalizeFolderInput(rawFolder);
      const entries = group.items
        .filter((item) => !stagedTrashIds.has(item.asset.id))
        .map((item) => ({ assetId: item.asset.id, folder: cleaned }));
      stageAssetsForFiling(entries);
      setGroupOverrideDrafts((prev) => ({ ...prev, [group.group_id]: cleaned }));
    },
    [showToast, stageAssetsForFiling, stagedTrashIds],
  );

  const handleStageSelectedForFiling = useCallback(() => {
    if (selectedIds.size === 0) return;
    if (!targetMainLibrary) {
      showToast('warning', 'Configure a main photo library first to choose a destination folder.');
      return;
    }
    setLibraryPickerTarget({
      kind: 'selected',
      assetIds: Array.from(selectedIds),
    });
  }, [selectedIds, showToast, targetMainLibrary]);

  const handleStageSelectedForTrash = useCallback(() => {
    if (selectedIds.size === 0) return;
    const ids = Array.from(selectedIds);
    if (immediateTrash) {
      void executeTrashIds(ids, true);
      return;
    }
    stageAssetsForTrash(ids);
  }, [executeTrashIds, immediateTrash, selectedIds, stageAssetsForTrash]);

  const handleShareSelected = useCallback(() => {
    if (!onShareAssets || selectedIds.size === 0) return;
    const ids = Array.from(selectedIds);
    const firstId = ids[0];
    const firstInfo = firstId !== undefined ? itemByAssetId.get(firstId) : undefined;
    const groupTitle = groups.find((g) => g.group_id === firstInfo?.groupId)?.title;
    onShareAssets(ids, groupTitle || activeInbox?.name || 'Phone Inbox Selection');
  }, [activeInbox?.name, groups, itemByAssetId, onShareAssets, selectedIds]);

  const launchPickBestShot = useCallback(
    (targetAssets: AssetSummary[]) => {
      if (!onOpenCloudApproval || targetAssets.length < 2 || targetAssets.length > 12) return;
      onOpenCloudApproval({
        operationType: 'cloud_burst_score',
        assets: targetAssets,
        bestShotContext: {
          source: 'inbox',
          onStageOthersForTrash: (otherIds) => {
            stageAssetsForTrash(otherIds);
            showToast(
              'success',
              `Staged ${otherIds.length} other ${otherIds.length === 1 ? 'photo' : 'photos'} for Trash.`,
            );
          },
          onAssetsPatched: (ids, patch) => {
            if (!patch.flag) return;
            const idSet = new Set(ids);
            setGroups((prev) =>
              prev.map((g) => ({
                ...g,
                items: g.items.map((it) =>
                  idSet.has(it.asset.id)
                    ? { ...it, asset: { ...it.asset, flag: patch.flag! } }
                    : it,
                ),
              })),
            );
          },
        },
      });
    },
    [onOpenCloudApproval, showToast, stageAssetsForTrash],
  );

  const handlePickBestShotSelected = useCallback(() => {
    launchPickBestShot(selectedAssets);
  }, [launchPickBestShot, selectedAssets]);

  const handleOpenCompareSelected = useCallback(() => {
    if (selectedAssets.length < 2 || selectedAssets.length > 12) return;
    setCompareAssets(selectedAssets);
  }, [selectedAssets]);

  const handleComparePickWinner = useCallback(
    (winnerId: number, otherIds: number[], rejectOrTrashOthers: boolean) => {
      const winnerFilename =
        itemByAssetId.get(winnerId)?.item.asset.filename ?? `Photo #${winnerId}`;
      setStagedTrashIds((prev) => {
        if (!prev.has(winnerId)) return prev;
        const next = new Set(prev);
        next.delete(winnerId);
        return next;
      });
      if (rejectOrTrashOthers && otherIds.length > 0) {
        stageAssetsForTrash(otherIds);
        showToast(
          'success',
          `Kept ${winnerFilename} & staged ${otherIds.length} other ${otherIds.length === 1 ? 'photo' : 'photos'} for Trash.`,
        );
      } else {
        showToast('success', `Kept ${winnerFilename}.`);
      }
      setSelectedIds(new Set());
      setCompareAssets(null);
    },
    [itemByAssetId, showToast, stageAssetsForTrash],
  );

  const handleCompareStageTrashIds = useCallback(
    (assetIds: number[]) => {
      if (assetIds.length === 1 && assetIds[0] !== undefined) {
        toggleAssetTrashStaging(assetIds[0]);
      } else if (assetIds.length > 1) {
        stageAssetsForTrash(assetIds);
      }
    },
    [stageAssetsForTrash, toggleAssetTrashStaging],
  );

  const handleCompareAskAiPickBest = useCallback(
    (assetIds: number[]) => {
      const targetAssets = assetIds
        .map((id) => itemByAssetId.get(id)?.item.asset)
        .filter((a): a is AssetSummary => a !== undefined);
      launchPickBestShot(targetAssets);
    },
    [itemByAssetId, launchPickBestShot],
  );

  const handleCompareSynthesizeBestTake = useCallback(
    (assetIds: number[]) => {
      if (!onOpenCloudApproval || assetIds.length < 2) return;
      const targetAssets = assetIds
        .map((id) => itemByAssetId.get(id)?.item.asset)
        .filter((a): a is AssetSummary => a !== undefined);
      if (targetAssets.length < 2) return;
      onOpenCloudApproval({
        operationType: 'cloud_synthesize_best',
        assets: targetAssets.slice(0, 6),
        baseAssetId: targetAssets[0]?.id,
        syncExecute: true,
      });
    },
    [itemByAssetId, onOpenCloudApproval],
  );

  // Execute atomic File to Main Library
  const handleExecuteFiling = useCallback(async () => {
    if (!targetMainLibrary || stagedFileEntries.length === 0) return;
    setFilingBusy(true);
    try {
      const res = await fileInboxItems({
        items: stagedFileEntries.map(([assetId, folder]) => ({
          asset_id: assetId,
          target_library_id: targetMainLibrary.id,
          target_folder: folder,
          normalize_filename: normalizeFilenames,
        })),
        normalize_filenames: normalizeFilenames,
      });

      const movedIds = new Set(
        res.results.filter((r) => r.status === 'moved').map((r) => r.asset_id),
      );
      if (movedIds.size > 0) {
        setGroups((prev) => removeAssetsFromGroups(prev, movedIds));
        setTotalItems((prev) => Math.max(0, prev - movedIds.size));
        setIndexedSummary((prev) => ({
          ...prev,
          total: Math.max(0, prev.total - movedIds.size),
        }));
        setStagedFileFolders((prev) => {
          const next = { ...prev };
          for (const id of movedIds) delete next[id];
          return next;
        });
        setSelectedIds((prev) => {
          const next = new Set(prev);
          for (const id of movedIds) next.delete(id);
          return next;
        });
        onLibraryChanged?.();
      }

      if (res.failed_count > 0) {
        const firstErr = res.results.find((r) => r.status === 'failed')?.error;
        showToast(
          'warning',
          `Filed ${res.moved_count} photo${res.moved_count === 1 ? '' : 's'} to ${targetMainLibrary.name}; ${res.failed_count} failed${firstErr ? ` (${firstErr})` : ''}.`,
        );
      } else {
        showToast(
          'success',
          `Filed ${res.moved_count} photo${res.moved_count === 1 ? '' : 's'} to ${targetMainLibrary.name} with zero re-indexing.`,
        );
      }
    } catch (err) {
      showToast(
        'error',
        `Filing failed: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setFilingBusy(false);
    }
  }, [
    normalizeFilenames,
    onLibraryChanged,
    showToast,
    stagedFileEntries,
    targetMainLibrary,
  ]);

  // Execute confirmed two-step Move to Trash
  const handleConfirmMoveToTrash = useCallback(async () => {
    const ids = Array.from(stagedTrashIds);
    if (ids.length === 0) return;
    await executeTrashIds(ids, false);
  }, [executeTrashIds, stagedTrashIds]);

  const openGroupFolderPicker = useCallback((group: InboxEventGroup) => {
    setLibraryPickerTarget({ kind: 'group', group });
  }, []);

  const openPhotoFolderPicker = useCallback((item: InboxItem, groupId: string) => {
    setLibraryPickerTarget({ kind: 'photo', item, groupId });
  }, []);

  const handleLibraryFolderPicked = useCallback(
    (folderPath: string, isNewFolder: boolean) => {
      const target = libraryPickerTarget;
      if (!target) return;
      const cleaned = normalizeFolderInput(folderPath);

      setNewFolderPaths((prev) => {
        const next = new Set(prev);
        if (isNewFolder && cleaned) {
          next.add(cleaned);
        } else if (cleaned) {
          next.delete(cleaned);
        }
        return next;
      });

      if (target.kind === 'group') {
        handleApplyFolderToGroup(target.group, cleaned);
      } else if (target.kind === 'selected') {
        stageAssetsForFiling(
          target.assetIds.map((assetId) => ({ assetId, folder: cleaned })),
        );
      } else {
        stageAssetsForFiling([{ assetId: target.item.asset.id, folder: cleaned }]);
      }

      setLibraryPickerTarget(null);
    },
    [handleApplyFolderToGroup, libraryPickerTarget, stageAssetsForFiling],
  );

  const pickerContext = useMemo(() => {
    if (!libraryPickerTarget) return null;

    if (libraryPickerTarget.kind === 'group') {
      const { group } = libraryPickerTarget;
      const consensus = summarizeGroupSuggestion(group, suggestionsByAssetId);
      const current =
        (group.group_id in groupOverrideDrafts
          ? groupOverrideDrafts[group.group_id]
          : undefined) ??
        consensus?.suggested_folder ??
        '';
      const suggested: SuggestedFolderOption[] = [];
      if (consensus) {
        suggested.push({
          folder: consensus.suggested_folder,
          is_new_folder: consensus.is_new_folder,
          reason: consensus.reason,
        });
        for (const alt of consensus.alternatives) {
          suggested.push({
            folder: alt.folder,
            is_new_folder: alt.is_new_folder,
            reason: alt.reason,
          });
        }
      }
      return {
        title: `Choose Folder for "${group.title}"`,
        currentFolder: current,
        suggestedFolders: suggested,
      };
    }

    if (libraryPickerTarget.kind === 'selected') {
      const { assetIds } = libraryPickerTarget;
      const stagedValues = new Set<string>();
      const suggested: SuggestedFolderOption[] = [];
      const seenGroupIds = new Set<string>();
      for (const assetId of assetIds) {
        if (assetId in stagedFileFolders) {
          stagedValues.add(stagedFileFolders[assetId] ?? '');
        }
        const perPhoto = suggestionsByAssetId[assetId];
        if (perPhoto) {
          suggested.push({
            folder: perPhoto.suggested_folder,
            is_new_folder: perPhoto.is_new_folder,
            reason: perPhoto.reason,
          });
          for (const alt of perPhoto.alternatives ?? []) {
            suggested.push({
              folder: alt.folder,
              is_new_folder: alt.is_new_folder,
              reason: alt.reason,
            });
          }
        }
        const info = itemByAssetId.get(assetId);
        if (info && !seenGroupIds.has(info.groupId)) {
          seenGroupIds.add(info.groupId);
          const groupObj = groups.find((g) => g.group_id === info.groupId);
          const consensus = groupObj
            ? summarizeGroupSuggestion(groupObj, suggestionsByAssetId)
            : null;
          if (consensus) {
            suggested.push({
              folder: consensus.suggested_folder,
              is_new_folder: consensus.is_new_folder,
              reason: consensus.reason,
            });
          }
        }
      }
      const singleItem =
        assetIds.length === 1 && assetIds[0] !== undefined
          ? itemByAssetId.get(assetIds[0])?.item
          : null;
      const sharedStagedFolder =
        stagedValues.size === 1 && assetIds.every((id) => id in stagedFileFolders)
          ? Array.from(stagedValues)[0] ?? ''
          : '';
      return {
        title: singleItem
          ? `Choose Folder for ${singleItem.asset.filename}`
          : `Choose Folder for ${assetIds.length} Selected Photos`,
        currentFolder: sharedStagedFolder,
        suggestedFolders: suggested,
      };
    }

    const { item, groupId } = libraryPickerTarget;
    const assetId = item.asset.id;
    const perPhoto = suggestionsByAssetId[assetId];
    const groupObj = groups.find((g) => g.group_id === groupId);
    const consensus = groupObj ? summarizeGroupSuggestion(groupObj, suggestionsByAssetId) : null;
    const current = assetId in stagedFileFolders ? (stagedFileFolders[assetId] ?? '') : '';
    const suggested: SuggestedFolderOption[] = [];
    if (perPhoto) {
      suggested.push({
        folder: perPhoto.suggested_folder,
        is_new_folder: perPhoto.is_new_folder,
        reason: perPhoto.reason,
      });
      for (const alt of perPhoto.alternatives ?? []) {
        suggested.push({
          folder: alt.folder,
          is_new_folder: alt.is_new_folder,
          reason: alt.reason,
        });
      }
    }
    if (consensus) {
      suggested.push({
        folder: consensus.suggested_folder,
        is_new_folder: consensus.is_new_folder,
        reason: consensus.reason,
      });
    }
    return {
      title: `Choose Folder for ${item.asset.filename}`,
      currentFolder: current,
      suggestedFolders: suggested,
    };
  }, [groupOverrideDrafts, groups, itemByAssetId, libraryPickerTarget, stagedFileFolders, suggestionsByAssetId]);

  // =========================================================================
  // Loading initial state
  // =========================================================================
  if (loading && inboxLibraries.length === 0 && groups.length === 0) {
    return (
      <div
        data-testid="inbox-view"
        className="flex h-full w-full items-center justify-center bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      >
        <div className="flex items-center gap-2.5 text-sm text-[var(--mm-fg-muted)]">
          <Loader2 className="w-4 h-4 animate-spin text-[var(--mm-accent)]" />
          <span>Loading Phone Inbox…</span>
        </div>
      </div>
    );
  }

  // =========================================================================
  // Empty / Onboarding State (no Inbox library configured yet)
  // =========================================================================
  if (!loading && inboxLibraries.length === 0) {
    return (
      <div
        data-testid="inbox-view"
        className="flex h-full w-full items-center justify-center bg-[var(--mm-bg)] text-[var(--mm-fg)] p-6 overflow-y-auto"
      >
        <div
          data-testid="inbox-onboarding-card"
          className="w-full max-w-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] p-7 space-y-5 shadow-xl mm-radius"
        >
          <div className="flex items-start gap-4">
            <div className="w-11 h-11 shrink-0 rounded-lg border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/12 flex items-center justify-center text-[var(--mm-accent)]">
              <Inbox className="w-5 h-5" />
            </div>
            <div className="space-y-1.5">
              <h1 className="text-lg font-semibold tracking-tight text-[var(--mm-fg)]">
                Phone Inbox &amp; Smart Filing
              </h1>
              <p className="text-xs leading-relaxed text-[var(--mm-fg-muted)]">
                Add a drop folder like Camera Uploads (Resilio / Syncthing) to review, edit,
                tag, trash duds, and file keepers straight into your main photo library with
                zero re-indexing.
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-[11px] text-[var(--mm-fg-muted)]">
            <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-1">
              <div className="flex items-center gap-1.5 font-medium text-[var(--mm-fg)]">
                <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Full First-Class AI</span>
              </div>
              <p>Thumbnails, EXIF, faces, and AI tags run right in the inbox.</p>
            </div>
            <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-1">
              <div className="flex items-center gap-1.5 font-medium text-[var(--mm-fg)]">
                <FolderCheck className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                <span>Smart Filing</span>
              </div>
              <p>Learns your existing folder structure and moves edits intact.</p>
            </div>
            <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-1">
              <div className="flex items-center gap-1.5 font-medium text-[var(--mm-fg)]">
                <Trash2 className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                <span>Safe Triage</span>
              </div>
              <p>Duplicate warnings and two-step Trash keep your archive clean.</p>
            </div>
          </div>

          {errorMessage && (
            <div className="px-3 py-2 text-xs border border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius">
              {errorMessage}
            </div>
          )}

          {toast && (
            <div
              role="status"
              data-testid="inbox-toast"
              className={`px-3 py-2 text-xs border mm-radius ${
                toast.tone === 'error'
                  ? 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)]'
                  : 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 text-[var(--mm-success)]'
              }`}
            >
              {toast.message}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              data-testid="choose-inbox-folder-btn"
              disabled={pickingFolder || addingFolder}
              onClick={() => void handleChooseInboxFolder()}
              className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 transition-opacity mm-radius"
            >
              {pickingFolder || addingFolder ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <FolderPlus className="w-4 h-4" />
              )}
              <span>Choose Inbox Folder…</span>
            </button>
          </div>
        </div>

        <FolderPickerModal
          open={folderPickerOpen}
          title="Choose Phone Inbox Folder"
          selectLabel="Use as Inbox Folder"
          onSelect={(path, suggestedName) => {
            setFolderPickerOpen(false);
            void registerInboxFolder(path, suggestedName);
          }}
          onClose={() => setFolderPickerOpen(false)}
        />
      </div>
    );
  }

  // =========================================================================
  // Main Phone Inbox Workspace
  // =========================================================================
  return (
    <div
      data-testid="inbox-view"
      className="flex flex-col h-full w-full overflow-hidden bg-[var(--mm-bg)] text-[var(--mm-fg)]"
    >
      {/* Top Header & Readiness Bar */}
      <header className="shrink-0 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 px-4 py-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5 min-w-0">
            <div className="flex items-center gap-2">
              <Inbox className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
              <h1 className="text-sm font-semibold tracking-tight">Phone Inbox</h1>
            </div>

            {inboxLibraries.length > 1 ? (
              <select
                aria-label="Select inbox folder"
                data-testid="inbox-library-selector"
                value={activeInbox?.id ?? ''}
                onChange={(e) => handleSwitchInboxLibrary(Number(e.target.value))}
                className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              >
                {inboxLibraries.map((lib) => (
                  <option key={lib.id} value={lib.id}>
                    {lib.name} ({lib.asset_count})
                  </option>
                ))}
              </select>
            ) : activeInbox ? (
              <span
                data-testid="active-inbox-badge"
                title={activeInbox.root_path}
                className="inline-flex items-center gap-1.5 px-2 py-0.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] mm-radius"
              >
                <span className="font-medium">{activeInbox.name}</span>
                <span className="text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                  {totalItems}
                </span>
              </span>
            ) : null}

            <button
              type="button"
              data-testid="add-inbox-folder-btn"
              disabled={pickingFolder || addingFolder}
              onClick={() => void handleChooseInboxFolder()}
              className="inline-flex items-center gap-1.5 h-7 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 disabled:opacity-50 transition-colors mm-radius"
            >
              {pickingFolder || addingFolder ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <FolderPlus className="w-3.5 h-3.5" />
              )}
              <span>Add Inbox Folder</span>
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {mainLibraries.length > 1 && (
              <label className="inline-flex items-center gap-1.5 text-xs text-[var(--mm-fg-muted)]">
                <span>Target:</span>
                <select
                  aria-label="Target main library"
                  data-testid="target-main-library-selector"
                  value={targetMainLibrary?.id ?? ''}
                  onChange={(e) => setTargetMainId(Number(e.target.value))}
                  className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                >
                  {mainLibraries.map((lib) => (
                    <option key={lib.id} value={lib.id}>
                      {lib.name}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <label
              title="When enabled, clicking Trash moves photos directly to OS Trash without staging"
              className={`inline-flex items-center gap-1.5 h-7 px-2.5 text-xs border cursor-pointer select-none transition-colors mm-radius ${
                immediateTrash
                  ? 'border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/14 text-[var(--mm-danger)] font-medium'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <input
                type="checkbox"
                data-testid="immediate-trash-toggle"
                checked={immediateTrash}
                onChange={(e) => handleToggleImmediateTrash(e.target.checked)}
                className="accent-[var(--mm-danger)]"
              />
              <span>Immediate Trash (skip staging)</span>
            </label>

            <button
              type="button"
              data-testid="rescan-inbox-btn"
              disabled={scanningInbox || !activeInbox}
              onClick={() => void handleRescanInbox()}
              className="inline-flex items-center gap-1.5 h-7 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 disabled:opacity-50 transition-colors mm-radius"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${scanningInbox ? 'animate-spin' : ''}`} />
              <span>Rescan Inbox</span>
            </button>

            <button
              type="button"
              data-testid="auto-suggest-folders-btn"
              disabled={suggesting || allLoadedAssetIds.length === 0 || !targetMainLibrary}
              onClick={() => void handleAutoSuggestFolders()}
              className="inline-flex items-center gap-1.5 h-7 px-3 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-45 transition-opacity mm-radius"
            >
              {suggesting ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              <span>Auto-Suggest Folders</span>
            </button>
          </div>
        </div>

        {/* Live Indexing Readiness Pills */}
        <div
          data-testid="inbox-readiness-bar"
          className="flex flex-wrap items-center justify-between gap-2 text-[11px]"
        >
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] font-mono-tabular mm-radius">
              <CheckCircle2
                className={`w-3 h-3 ${
                  indexedSummary.total > 0 &&
                  indexedSummary.thumbs_done >= indexedSummary.total
                    ? 'text-[var(--mm-success)]'
                    : 'text-[var(--mm-accent)]'
                }`}
              />
              <span>
                Thumbs {indexedSummary.thumbs_done}/{indexedSummary.total}
              </span>
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] font-mono-tabular mm-radius">
              <span>
                EXIF {indexedSummary.exif_done}/{indexedSummary.total}
              </span>
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] font-mono-tabular mm-radius">
              <span>
                Faces {indexedSummary.faces_done}/{indexedSummary.total}
              </span>
            </span>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] font-mono-tabular mm-radius">
              <span>
                AI Tags {indexedSummary.vlm_done}/{indexedSummary.total}
              </span>
            </span>

            {indexedSummary.duplicates_in_main > 0 && (
              <button
                type="button"
                data-testid="duplicates-in-main-pill"
                onClick={() => setDuplicatesOnly((prev) => !prev)}
                className={`inline-flex items-center gap-1 px-2 py-0.5 border font-medium transition-colors mm-radius ${
                  duplicatesOnly
                    ? 'border-[var(--mm-warning)] bg-[var(--mm-warning)]/25 text-[var(--mm-warning)]'
                    : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/20'
                }`}
              >
                <Copy className="w-3 h-3" />
                <span>
                  {indexedSummary.duplicates_in_main} Already in Main Library
                </span>
                {duplicatesOnly && <X className="w-3 h-3 ml-0.5" />}
              </button>
            )}

            {(ignoredCount > 0 || showIgnored) && (
              <button
                type="button"
                data-testid="inbox-show-ignored-btn"
                onClick={handleToggleShowIgnored}
                className={`inline-flex items-center gap-1 px-2 py-0.5 border font-medium transition-colors mm-radius ${
                  showIgnored
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                }`}
              >
                {showIgnored ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                <span>
                  {showIgnored
                    ? `Viewing Ignored (${ignoredCount})`
                    : `Show Ignored (${ignoredCount})`}
                </span>
                {showIgnored && <X className="w-3 h-3 ml-0.5" />}
              </button>
            )}
          </div>
        </div>
      </header>

      {/* Toast & Error Banner */}
      {(toast || errorMessage) && (
        <div className="shrink-0 px-4 pt-2.5 space-y-2">
          {errorMessage && (
            <div className="flex items-center justify-between gap-2 px-3 py-2 text-xs border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
              <span>{errorMessage}</span>
              <button
                type="button"
                onClick={() => void loadInbox({ libraryId: activeInboxId, offset: 0 })}
                className="px-2 py-0.5 border border-[var(--mm-danger)]/45 hover:bg-[var(--mm-danger)]/15 mm-radius"
              >
                Retry
              </button>
            </div>
          )}
          {toast && (
            <div
              role="status"
              data-testid="inbox-toast"
              className={`flex items-center justify-between gap-2 px-3 py-2 text-xs border mm-radius ${
                toast.tone === 'error'
                  ? 'border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
                  : toast.tone === 'warning'
                    ? 'border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                    : 'border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
              }`}
            >
              <span>{toast.message}</span>
              <button
                type="button"
                aria-label="Dismiss notification"
                onClick={() => setToast(null)}
                className="opacity-70 hover:opacity-100"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>
      )}

      {/* Scrollable Event-Grouped Triage Workspace + Floating Selection Bar */}
      <div className="relative flex-1 min-h-0 flex flex-col">
        <main
          className={`flex-1 overflow-y-auto px-4 py-4 space-y-5 ${
            selectedIds.size > 0 ? 'pb-20' : ''
          }`}
        >
        {visibleGroups.length === 0 ? (
          <div
            data-testid="inbox-all-caught-up"
            className="mx-auto my-12 max-w-md border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 p-6 text-center space-y-3 mm-radius"
          >
            <CheckCircle2 className="w-8 h-8 mx-auto text-[var(--mm-success)]" />
            <div className="space-y-1">
              <h2 className="text-sm font-semibold text-[var(--mm-fg)]">
                {duplicatesOnly
                  ? 'No duplicates found in Main Library'
                  : 'Phone Inbox is all caught up'}
              </h2>
              <p className="text-xs text-[var(--mm-fg-muted)]">
                {duplicatesOnly
                  ? 'All remaining inbox photos are unique relative to your main photo library.'
                  : 'Drop new photos into your watched folder or rescan to pull in fresh uploads.'}
              </p>
            </div>
            <div className="flex items-center justify-center gap-2 pt-1">
              {duplicatesOnly ? (
                <button
                  type="button"
                  onClick={() => setDuplicatesOnly(false)}
                  className="px-3 py-1.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] mm-radius"
                >
                  Show All Inbox Items
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleRescanInbox()}
                  disabled={scanningInbox}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${scanningInbox ? 'animate-spin' : ''}`} />
                  <span>Rescan Inbox</span>
                </button>
              )}
            </div>
          </div>
        ) : (
          visibleGroups.map((group) => {
            const groupSuggestion = summarizeGroupSuggestion(group, suggestionsByAssetId);
            const hasExplicitGroupFolder = group.group_id in groupOverrideDrafts;
            const effectiveGroupFolder = hasExplicitGroupFolder
              ? groupOverrideDrafts[group.group_id]
              : groupSuggestion?.suggested_folder;
            const isGroupFolderNew = Boolean(
              effectiveGroupFolder &&
                (newFolderPaths.has(effectiveGroupFolder) ||
                  (groupSuggestion?.suggested_folder === effectiveGroupFolder &&
                    groupSuggestion.is_new_folder)),
            );
            const groupFolderDisplay =
              effectiveGroupFolder === undefined
                ? null
                : effectiveGroupFolder === ''
                  ? `${targetMainLibrary?.name ?? 'Main Library'} (Root)`
                  : effectiveGroupFolder;
            const groupAssetIds = group.items.map((item) => item.asset.id);
            const allGroupSelected =
              groupAssetIds.length > 0 && groupAssetIds.every((id) => selectedIds.has(id));
            const groupStagedCount = groupAssetIds.filter((id) => id in stagedFileFolders).length;

            return (
              <section
                key={group.group_id}
                data-testid={`inbox-group-${group.group_id}`}
                className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 overflow-hidden mm-radius"
              >
                {/* Event Group Header */}
                <div className="px-4 py-3 border-b border-[var(--mm-border)]/80 flex flex-wrap items-center justify-between gap-2 bg-[var(--mm-bg-elevated)]">
                  <div className="flex flex-wrap items-center gap-2.5 min-w-0">
                    <button
                      type="button"
                      onClick={() => handleToggleSelectGroup(group)}
                      aria-label={
                        allGroupSelected
                          ? `Deselect group ${group.title}`
                          : `Select group ${group.title}`
                      }
                      className={`w-4 h-4 rounded border flex items-center justify-center transition-colors shrink-0 ${
                        allGroupSelected
                          ? 'bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[#11121a]'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      {allGroupSelected && <Check className="w-3 h-3" />}
                    </button>

                    <h2 className="text-sm font-semibold text-[var(--mm-fg)] truncate">
                      {group.title}
                    </h2>

                    <span className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                      <Calendar className="w-3 h-3" />
                      <span>{group.date_label}</span>
                    </span>

                    {group.location_label && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)]">
                        <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
                        <span>{group.location_label}</span>
                      </span>
                    )}

                    {group.people_names.length > 0 && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)]">
                        <Users className="w-3 h-3 text-[var(--mm-accent)]" />
                        <span>{group.people_names.join(', ')}</span>
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2 text-[11px] font-mono-tabular">
                    {groupStagedCount > 0 && (
                      <span className="px-2 py-0.5 border border-emerald-500/40 bg-emerald-500/12 text-emerald-300 mm-radius">
                        {groupStagedCount}/{group.item_count} staged
                      </span>
                    )}
                    <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-radius">
                      {group.item_count} {group.item_count === 1 ? 'item' : 'items'}
                    </span>
                    <button
                      type="button"
                      disabled={ignoringBusy}
                      data-testid={`inbox-ignore-group-${group.group_id}`}
                      onClick={() => void handleIgnoreOrRestoreAssets(groupAssetIds, showIgnored)}
                      title={
                        showIgnored
                          ? 'Restore this group back to Phone Inbox'
                          : 'Ignore this group (hide from Inbox without deleting)'
                      }
                      className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 disabled:opacity-45 transition-colors mm-radius font-sans"
                    >
                      {showIgnored ? (
                        <Eye className="w-3 h-3 text-[var(--mm-accent)]" />
                      ) : (
                        <EyeOff className="w-3 h-3" />
                      )}
                      <span>{showIgnored ? 'Restore' : 'Ignore'}</span>
                    </button>
                  </div>
                </div>

                {/* Smart Folder Suggestion & Override Bar */}
                <div
                  data-testid={`group-suggestion-bar-${group.group_id}`}
                  className="px-4 py-2.5 border-b border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/50 flex flex-wrap items-center justify-between gap-3"
                >
                  <div className="flex flex-wrap items-center gap-2 min-w-0 flex-1">
                    {groupSuggestion ? (
                      <>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                          <span className="text-xs text-[var(--mm-fg-muted)]">Suggested:</span>
                          <code
                            data-testid={`group-suggested-folder-${group.group_id}`}
                            className="px-1.5 py-0.5 text-xs font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                          >
                            {groupSuggestion.suggested_folder}
                          </code>
                          {groupSuggestion.is_new_folder && (
                            <span
                              data-testid={`group-new-folder-pill-${group.group_id}`}
                              className="px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius"
                            >
                              New folder
                            </span>
                          )}
                          <span
                            data-testid={`group-confidence-${group.group_id}`}
                            className="px-1.5 py-0.5 text-[10px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-radius"
                          >
                            {Math.round(groupSuggestion.confidence * 100)}%
                          </span>
                        </div>
                        <span
                          data-testid={`group-reason-${group.group_id}`}
                          className="text-xs text-[var(--mm-fg-muted)]"
                        >
                          {groupSuggestion.reason}
                        </span>
                        <button
                          type="button"
                          data-testid={`accept-suggestion-btn-${group.group_id}`}
                          onClick={() => handleAcceptGroupSuggestion(group, groupSuggestion)}
                          className="inline-flex items-center gap-1 h-7 px-2.5 text-xs font-medium border border-emerald-500/50 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 transition-colors mm-radius"
                        >
                          <Check className="w-3.5 h-3.5" />
                          <span>Accept</span>
                        </button>
                      </>
                    ) : (
                      <span className="text-xs text-[var(--mm-fg-muted)]">
                        Click <strong>Auto-Suggest Folders</strong> or choose a destination folder
                        for this event.
                      </span>
                    )}
                  </div>

                  {/* Visual Folder Selector Button + Apply to Entire Group */}
                  <div className="flex flex-wrap items-center gap-1.5 min-w-0 max-w-full">
                    <button
                      type="button"
                      disabled={!targetMainLibrary}
                      onClick={() => openGroupFolderPicker(group)}
                      title={
                        groupFolderDisplay ??
                        'Click to browse your main library folders or create a new folder'
                      }
                      aria-label={`Choose destination folder for ${group.title}`}
                      data-testid={`group-folder-picker-btn-${group.group_id}`}
                      className="inline-flex items-center justify-between gap-2 h-8 min-w-[230px] max-w-md flex-1 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] disabled:opacity-45 transition-colors mm-radius"
                    >
                      <span className="flex items-center gap-1.5 min-w-0 flex-1">
                        <FolderOpen
                          className={`w-3.5 h-3.5 shrink-0 ${
                            isGroupFolderNew
                              ? 'text-emerald-400'
                              : groupFolderDisplay
                                ? 'text-[var(--mm-accent)]'
                                : 'text-[var(--mm-fg-muted)]'
                          }`}
                        />
                        {groupFolderDisplay ? (
                          <span className="truncate font-mono-tabular text-left">
                            {groupFolderDisplay}
                          </span>
                        ) : (
                          <span className="truncate text-[var(--mm-fg-muted)] text-left">
                            Choose destination folder…
                          </span>
                        )}
                        {isGroupFolderNew && (
                          <span
                            data-testid={`group-folder-new-badge-${group.group_id}`}
                            className="px-1.5 py-0.2 text-[9px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 rounded shrink-0"
                          >
                            NEW
                          </span>
                        )}
                      </span>
                      <span className="inline-flex items-center gap-0.5 text-[11px] text-[var(--mm-fg-muted)] shrink-0">
                        <span>Choose…</span>
                        <ChevronDown className="w-3.5 h-3.5" />
                      </span>
                    </button>
                    <button
                      type="button"
                      data-testid={`apply-group-folder-btn-${group.group_id}`}
                      onClick={() => handleApplyFolderToGroup(group, effectiveGroupFolder)}
                      className="inline-flex items-center gap-1 h-8 px-2.5 text-xs font-medium border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)] transition-colors shrink-0 mm-radius"
                    >
                      <FolderInput className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Apply to Entire Group</span>
                    </button>
                  </div>
                </div>

                {/* Alternative folder chips (if provided by suggestion engine) */}
                {groupSuggestion && groupSuggestion.alternatives.length > 0 && (
                  <div className="px-4 py-1.5 border-b border-[var(--mm-border)]/50 bg-[var(--mm-bg)]/30 flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-[var(--mm-fg-muted)]">Alternatives:</span>
                    {groupSuggestion.alternatives.slice(0, 4).map((alt) => (
                      <button
                        key={alt.folder}
                        type="button"
                        onClick={() => handleApplyFolderToGroup(group, alt.folder)}
                        title={alt.reason}
                        className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)] font-mono-tabular mm-radius"
                      >
                        <span>{alt.folder}</span>
                        {alt.is_new_folder && (
                          <span className="text-[9px] text-emerald-300 uppercase">new</span>
                        )}
                      </button>
                    ))}
                  </div>
                )}

                {/* Photo Grid */}
                <div className="p-3 grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-3">
                  {group.items.map((item) => {
                    const asset = item.asset;
                    const isSelected = selectedIds.has(asset.id);
                    const hasStagedFolder = asset.id in stagedFileFolders;
                    const stagedFolder = stagedFileFolders[asset.id];
                    const isStagedFolderNew = Boolean(
                      stagedFolder && newFolderPaths.has(stagedFolder),
                    );
                    const isStagedTrash = stagedTrashIds.has(asset.id);
                    const perPhotoSuggestion = suggestionsByAssetId[asset.id];

                    const ringClass = isStagedTrash
                      ? 'border-[var(--mm-danger)] ring-1 ring-[var(--mm-danger)]/60'
                      : hasStagedFolder
                        ? 'border-emerald-500/80 ring-1 ring-emerald-500/40'
                        : isSelected
                          ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]/60'
                          : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/50';

                    return (
                      <article
                        key={asset.id}
                        data-testid={`inbox-tile-${asset.id}`}
                        className={`group flex flex-col overflow-hidden bg-[var(--mm-bg)] border transition-colors mm-radius ${ringClass}`}
                      >
                        {/* Thumbnail Surface (click anywhere to select, dblclick or pill to open full size) */}
                        <div
                          className="relative aspect-[4/3] w-full overflow-hidden select-none"
                          style={{ backgroundColor: placeholderBg(asset.blurhash_or_color) }}
                        >
                          <button
                            type="button"
                            data-testid={`inbox-select-surface-${asset.id}`}
                            aria-pressed={isSelected}
                            aria-label={
                              isSelected
                                ? `Deselect ${asset.filename}`
                                : `Select ${asset.filename}`
                            }
                            onClick={(e) => handleToggleSelectAsset(asset.id, e.shiftKey)}
                            onDoubleClick={(e) => {
                              e.stopPropagation();
                              onOpenAsset(asset, allFlatAssets);
                            }}
                            className="block w-full h-full focus:outline-none cursor-pointer"
                          >
                            <img
                              src={inboxThumbUrl(asset, 'grid_640')}
                              alt={asset.filename}
                              loading="lazy"
                              className={`w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.02] ${
                                isStagedTrash ? 'opacity-45 grayscale' : ''
                              }`}
                            />
                          </button>

                          {/* Selection Checkbox (visually synced, supports Shift+Click without double-toggle) */}
                          <label
                            onClick={(e) => e.stopPropagation()}
                            className={`absolute top-1.5 left-1.5 z-10 inline-flex items-center justify-center w-5 h-5 rounded border cursor-pointer transition-colors ${
                              isSelected
                                ? 'bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[#11121a]'
                                : 'bg-black/65 border-white/35 hover:border-[var(--mm-accent)]'
                            }`}
                          >
                            <input
                              type="checkbox"
                              checked={isSelected}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleToggleSelectAsset(asset.id, e.shiftKey);
                              }}
                              onChange={() => {}}
                              aria-label={`Select ${asset.filename}`}
                              data-testid={`inbox-checkbox-${asset.id}`}
                              className="sr-only"
                            />
                            {isSelected && <Check className="w-3.5 h-3.5 stroke-[3]" />}
                          </label>

                          {/* Top-Right Status Badges */}
                          <div className="absolute top-1.5 right-1.5 z-10 flex flex-wrap justify-end gap-1 pointer-events-none">
                            {asset.media_type === 'video' && (
                              <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-white rounded">
                                <Film className="w-2.5 h-2.5" />
                                {formatDuration(asset.duration_sec)}
                              </span>
                            )}
                            {asset.rating > 0 && (
                              <span
                                data-testid={`inbox-rating-${asset.id}`}
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular bg-black/75 text-amber-300 rounded"
                              >
                                <Star className="w-2.5 h-2.5 fill-amber-300" />
                                {asset.rating}
                              </span>
                            )}
                            {asset.flag !== 'none' && (
                              <span
                                data-testid={`inbox-flag-${asset.id}`}
                                className={`inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] uppercase font-medium rounded ${
                                  asset.flag === 'pick'
                                    ? 'bg-emerald-600/85 text-white'
                                    : 'bg-rose-600/85 text-white'
                                }`}
                              >
                                <Flag className="w-2.5 h-2.5" />
                                {asset.flag}
                              </span>
                            )}
                          </div>

                          {/* Bottom Overlay: Status Badges (left) + Open Full Size Pill (right) */}
                          <div className="absolute bottom-1.5 left-1.5 right-1.5 z-10 flex items-end justify-between gap-1 pointer-events-none">
                            <div className="flex flex-wrap items-center gap-1 min-w-0">
                              {item.has_edits && (
                                <span
                                  data-testid={`inbox-edited-badge-${asset.id}`}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium bg-indigo-600/90 text-white rounded"
                                >
                                  <SlidersHorizontal className="w-2.5 h-2.5" />
                                  Edited
                                </span>
                              )}
                              {item.has_variants && (
                                <span
                                  data-testid={`inbox-variant-badge-${asset.id}`}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium bg-purple-600/90 text-white rounded"
                                >
                                  <Wand2 className="w-2.5 h-2.5" />
                                  AI Cleanup
                                </span>
                              )}
                              {item.duplicate_in_main && (
                                <span
                                  data-testid={`duplicate-in-main-badge-${asset.id}`}
                                  title={`Already in Main Library at ${item.duplicate_in_main.rel_path}`}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-semibold bg-amber-500/95 text-[#11121a] rounded"
                                >
                                  <AlertTriangle className="w-2.5 h-2.5" />
                                  Duplicate in Main
                                </span>
                              )}
                            </div>

                            <button
                              type="button"
                              data-testid={`inbox-open-asset-${asset.id}`}
                              aria-label={`Open ${asset.filename} full size`}
                              title="Open full size in Loupe"
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenAsset(asset, allFlatAssets);
                              }}
                              onDoubleClick={(e) => e.stopPropagation()}
                              className="pointer-events-auto shrink-0 inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium rounded-full bg-black/75 hover:bg-black/90 text-white/95 border border-white/20 hover:border-[var(--mm-accent)]/80 backdrop-blur-xs shadow opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
                            >
                              <Maximize2 className="w-2.5 h-2.5" />
                              <span>Open Full Size</span>
                            </button>
                          </div>
                        </div>

                        {/* Tile Footer: Filename, Staging Status & Per-Photo Actions */}
                        <div className="p-2 space-y-1.5 flex-1 flex flex-col justify-between text-[11px]">
                          <div className="flex items-center justify-between gap-1">
                            <span
                              className="truncate font-mono-tabular text-[var(--mm-fg)]"
                              title={item.rel_path}
                            >
                              {asset.filename}
                            </span>
                            <div className="flex items-center gap-1 shrink-0">
                              <button
                                type="button"
                                data-testid={`photo-override-btn-${asset.id}`}
                                disabled={!targetMainLibrary}
                                title="Choose destination folder for this photo"
                                aria-label={`Override folder for ${asset.filename}`}
                                onClick={() => openPhotoFolderPicker(item, group.group_id)}
                                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:bg-[var(--mm-bg-elevated)] disabled:opacity-40 rounded"
                              >
                                <Edit3 className="w-3 h-3" />
                              </button>
                              <button
                                type="button"
                                data-testid={`photo-trash-toggle-${asset.id}`}
                                disabled={trashingBusy}
                                title={
                                  immediateTrash
                                    ? 'Move immediately to OS Trash'
                                    : isStagedTrash
                                      ? 'Remove from Trash staging'
                                      : 'Stage for Trash'
                                }
                                aria-label={
                                  immediateTrash
                                    ? `Move ${asset.filename} immediately to Trash`
                                    : isStagedTrash
                                      ? `Unstage ${asset.filename} from Trash`
                                      : `Stage ${asset.filename} for Trash`
                                }
                                onClick={() => toggleAssetTrashStaging(asset.id)}
                                className={`p-1 rounded disabled:opacity-40 ${
                                  isStagedTrash
                                    ? 'text-[var(--mm-danger)] bg-[var(--mm-danger)]/15'
                                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] hover:bg-[var(--mm-bg-elevated)]'
                                }`}
                              >
                                <Trash2 className="w-3 h-3" />
                              </button>
                            </div>
                          </div>

                          {/* Staged pill (click folder to re-open Library Folder Picker; 1-click Unstage) */}
                          {hasStagedFolder && (
                            <div
                              data-testid={`staged-file-pill-${asset.id}`}
                              className="flex items-center justify-between gap-1 px-1.5 py-0.5 bg-emerald-500/12 border border-emerald-500/35 text-emerald-300 rounded"
                            >
                              <button
                                type="button"
                                data-testid={`photo-folder-badge-btn-${asset.id}`}
                                disabled={!targetMainLibrary}
                                title={`Change destination folder (${stagedFolder || 'Library Root'})`}
                                onClick={() => openPhotoFolderPicker(item, group.group_id)}
                                className="flex items-center gap-1 min-w-0 flex-1 text-left hover:underline focus:outline-none"
                              >
                                <span className="truncate font-mono-tabular text-[10px]">
                                  → {stagedFolder || 'Library Root'}
                                </span>
                                {isStagedFolderNew && (
                                  <span className="px-1 text-[8px] font-semibold uppercase tracking-wide border border-emerald-400/50 bg-emerald-500/20 text-emerald-200 rounded shrink-0">
                                    NEW
                                  </span>
                                )}
                              </button>
                              <button
                                type="button"
                                data-testid={`unstage-photo-btn-${asset.id}`}
                                aria-label={`Unstage ${asset.filename}`}
                                onClick={() => unstageAssetFromFiling(asset.id)}
                                className="inline-flex items-center gap-0.5 px-1 py-0.2 text-[9px] font-medium border border-emerald-400/40 bg-emerald-500/15 hover:bg-emerald-500/30 text-emerald-200 rounded shrink-0"
                              >
                                <X className="w-2.5 h-2.5" />
                                <span>Unstage</span>
                              </button>
                            </div>
                          )}

                          {isStagedTrash && (
                            <div
                              data-testid={`staged-trash-pill-${asset.id}`}
                              className="flex items-center justify-between gap-1 px-1.5 py-0.5 bg-[var(--mm-danger)]/15 border border-[var(--mm-danger)]/40 text-[var(--mm-danger)] rounded"
                            >
                              <span className="text-[10px] font-medium">Staged for Trash</span>
                              <button
                                type="button"
                                data-testid={`unstage-photo-btn-${asset.id}`}
                                aria-label={`Cancel trash staging for ${asset.filename}`}
                                onClick={() => toggleAssetTrashStaging(asset.id)}
                                className="inline-flex items-center gap-0.5 px-1 py-0.2 text-[9px] font-medium border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/15 hover:bg-[var(--mm-danger)]/30 text-[var(--mm-danger)] rounded shrink-0"
                              >
                                <X className="w-2.5 h-2.5" />
                                <span>Unstage</span>
                              </button>
                            </div>
                          )}

                          {!hasStagedFolder && !isStagedTrash && (
                            <div className="space-y-1">
                              <button
                                type="button"
                                data-testid={`photo-stage-file-btn-${asset.id}`}
                                disabled={!targetMainLibrary}
                                onClick={() => openPhotoFolderPicker(item, group.group_id)}
                                className="inline-flex items-center gap-1 text-[10px] text-[var(--mm-fg-muted)] hover:text-emerald-300 disabled:opacity-40"
                              >
                                <FolderInput className="w-3 h-3" />
                                <span>Stage for Filing</span>
                              </button>
                              {perPhotoSuggestion && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    stageAssetsForFiling([
                                      {
                                        assetId: asset.id,
                                        folder: perPhotoSuggestion.suggested_folder,
                                      },
                                    ])
                                  }
                                  className="block w-full text-left truncate text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)]"
                                  title={`Optional AI suggestion: click to stage for ${perPhotoSuggestion.suggested_folder}`}
                                >
                                  + {perPhotoSuggestion.suggested_folder}
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </article>
                    );
                  })}
                </div>
              </section>
            );
          })
        )}

        {hasMore && nextOffset !== null && (
          <div className="flex justify-center pt-2 pb-4">
            <button
              type="button"
              data-testid="inbox-load-more"
              disabled={loadingMore}
              onClick={() =>
                void loadInbox({
                  libraryId: activeInboxId,
                  offset: nextOffset,
                  append: true,
                })
              }
              className="inline-flex items-center gap-2 px-4 py-1.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] disabled:opacity-50 mm-radius"
            >
              {loadingMore && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              <span>Load More Inbox Items</span>
            </button>
          </div>
        )}
        </main>

        {/* Elevated Floating Selection Action Bar (centered right above bottom filing bar) */}
        {selectedIds.size > 0 && (
          <div
            role="region"
            aria-label="Inbox selection actions"
            data-testid="inbox-selection-toolbar"
            className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 max-w-[95%] flex flex-wrap items-center gap-2 px-3.5 py-2 border border-[var(--mm-accent)]/75 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-md shadow-2xl ring-1 ring-[var(--mm-accent)]/25 mm-radius text-xs"
          >
            <span
              data-testid="inbox-selection-count"
              className={`inline-flex items-center gap-1.5 font-mono-tabular font-semibold whitespace-nowrap ${
                selectedGroupCount > 1
                  ? 'px-2 py-0.5 rounded bg-amber-500/18 border border-amber-400/50 text-amber-300'
                  : 'text-[var(--mm-accent)]'
              }`}
            >
              <span>
                {selectedGroupCount > 1
                  ? `${selectedIds.size} selected across ${selectedGroupCount} groups`
                  : `${selectedIds.size} selected`}
              </span>
            </span>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            {selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                data-testid="inbox-compare-selected-btn"
                onClick={handleOpenCompareSelected}
                title="Compare selected photos side-by-side"
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 transition-opacity mm-radius whitespace-nowrap"
              >
                <Columns2 className="w-3.5 h-3.5" />
                <span>Compare</span>
              </button>
            )}

            {onOpenCloudApproval && selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                data-testid="inbox-pick-best-shot-btn"
                onClick={handlePickBestShotSelected}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] font-semibold border border-amber-400/65 bg-amber-500/18 text-amber-300 hover:bg-amber-500/28 transition-colors mm-radius whitespace-nowrap"
                title="Ask Cloud AI to compare these photos and pick the best shot"
              >
                <Sparkles className="w-3.5 h-3.5" />
                <span>Pick Best Shot</span>
              </button>
            )}

            <button
              type="button"
              data-testid="stage-selected-file-btn"
              onClick={handleStageSelectedForFiling}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-emerald-500/50 bg-emerald-500/14 text-emerald-300 hover:bg-emerald-500/24 transition-colors mm-radius whitespace-nowrap"
            >
              <FolderInput className="w-3.5 h-3.5" />
              <span>Stage for Filing</span>
            </button>

            <button
              type="button"
              disabled={trashingBusy}
              data-testid="stage-selected-trash-btn"
              onClick={handleStageSelectedForTrash}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/14 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/24 disabled:opacity-45 transition-colors mm-radius whitespace-nowrap"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>{immediateTrash ? 'Move to OS Trash' : 'Stage for Trash'}</span>
            </button>

            <button
              type="button"
              disabled={ignoringBusy}
              data-testid="inbox-ignore-selected-btn"
              onClick={() => void handleIgnoreOrRestoreAssets(Array.from(selectedIds), showIgnored)}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-45 transition-colors mm-radius whitespace-nowrap"
            >
              {showIgnored ? (
                <Eye className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
              ) : (
                <EyeOff className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
              )}
              <span>{showIgnored ? 'Restore' : 'Ignore'}</span>
            </button>

            {onSetLocation && (
              <button
                type="button"
                data-testid="inbox-geotag-selected-btn"
                onClick={() => {
                  const chosen = allFlatAssets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) onSetLocation(chosen);
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] transition-colors mm-radius whitespace-nowrap"
              >
                <MapPin className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Set Location</span>
              </button>
            )}

            {onShareAssets && (
              <button
                type="button"
                data-testid="share-selected-btn"
                onClick={handleShareSelected}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/14 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/24 transition-colors mm-radius whitespace-nowrap"
              >
                <Share2 className="w-3.5 h-3.5" />
                <span>Share Selected</span>
              </button>
            )}

            <button
              type="button"
              data-testid="inbox-clear-selection-btn"
              onClick={() => setSelectedIds(new Set())}
              className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-danger)]/60 transition-colors mm-radius whitespace-nowrap"
            >
              <X className="w-3 h-3" />
              <span>Clear</span>
            </button>
          </div>
        )}
      </div>

      {/* Sticky Bottom Action & Filing Bar */}
      <footer
        data-testid="inbox-action-bar"
        className="shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 backdrop-blur px-4 py-3 flex flex-wrap items-center justify-between gap-3"
      >
        <div className="flex flex-wrap items-center gap-4 text-xs">
          <div
            data-testid="inbox-staged-counts"
            className="flex items-center gap-2 font-mono-tabular"
          >
            <span className="text-emerald-300 font-medium">
              {readyToFileCount} Ready to File
            </span>
            <span className="text-[var(--mm-fg-muted)]">·</span>
            <span className="text-[var(--mm-danger)] font-medium">
              {stagedTrashCount} Staged for Trash
            </span>
          </div>

          {(readyToFileCount > 0 || stagedTrashCount > 0) && (
            <button
              type="button"
              data-testid="clear-all-staged-btn"
              onClick={handleClearAllStaged}
              className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-danger)]/60 transition-colors mm-radius"
            >
              <X className="w-3 h-3" />
              <span>Clear All Staged</span>
            </button>
          )}

          <label className="inline-flex items-center gap-2 text-xs text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] cursor-pointer select-none">
            <input
              type="checkbox"
              data-testid="normalize-filenames-toggle"
              checked={normalizeFilenames}
              onChange={(e) => setNormalizeFilenames(e.target.checked)}
              className="rounded border-[var(--mm-border)] accent-[var(--mm-accent)]"
            />
            <span>Normalize filenames (YYYYMMDD-HHMMSS_Camera)</span>
          </label>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Move to Trash with explicit inline two-step confirmation */}
          {confirmTrashOpen ? (
            <div
              data-testid="trash-confirm-inline"
              className="inline-flex items-center gap-1.5 px-2 py-1 border border-[var(--mm-danger)]/55 bg-[var(--mm-danger)]/12 mm-radius"
            >
              <span className="text-xs text-[var(--mm-danger)] font-medium px-1">
                Move {stagedTrashCount} to Trash?
              </span>
              <button
                type="button"
                data-testid="confirm-move-to-trash-btn"
                disabled={trashingBusy}
                onClick={() => void handleConfirmMoveToTrash()}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-semibold bg-[var(--mm-danger)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                {trashingBusy && <Loader2 className="w-3 h-3 animate-spin" />}
                <span>Confirm Move to Trash</span>
              </button>
              <button
                type="button"
                data-testid="cancel-move-to-trash-btn"
                disabled={trashingBusy}
                onClick={() => setConfirmTrashOpen(false)}
                className="px-2 py-1 text-xs text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Cancel
              </button>
            </div>
          ) : (
            <button
              type="button"
              data-testid="move-to-trash-btn"
              disabled={stagedTrashCount === 0 || trashingBusy}
              onClick={() => setConfirmTrashOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/20 disabled:opacity-40 transition-colors mm-radius"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>Move {stagedTrashCount} to Trash</span>
            </button>
          )}

          {/* File N Photos to Main Library */}
          <button
            type="button"
            data-testid="file-to-main-btn"
            disabled={readyToFileCount === 0 || !targetMainLibrary || filingBusy}
            onClick={() => void handleExecuteFiling()}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold bg-emerald-500 text-[#0d1410] hover:bg-emerald-400 disabled:opacity-40 transition-colors mm-radius"
          >
            {filingBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <FolderCheck className="w-3.5 h-3.5" />
            )}
            <span>
              File {readyToFileCount} {readyToFileCount === 1 ? 'Photo' : 'Photos'} to Main Library
              {targetMainLibrary ? ` (${targetMainLibrary.name})` : ''}
            </span>
          </button>
        </div>
      </footer>

      {/* Fallback In-App Directory Browser */}
      <FolderPickerModal
        open={folderPickerOpen}
        title="Choose Phone Inbox Folder"
        selectLabel="Use as Inbox Folder"
        onSelect={(path, suggestedName) => {
          setFolderPickerOpen(false);
          void registerInboxFolder(path, suggestedName);
        }}
        onClose={() => setFolderPickerOpen(false)}
      />

      {/* Visual Library Folder Picker Modal */}
      {targetMainLibrary && (
        <LibraryFolderPickerModal
          isOpen={libraryPickerTarget !== null}
          libraryId={targetMainLibrary.id}
          libraryName={targetMainLibrary.name}
          libraryRootPath={targetMainLibrary.root_path}
          currentFolder={pickerContext?.currentFolder ?? ''}
          existingFolders={existingFolders}
          suggestedFolders={pickerContext?.suggestedFolders}
          title={pickerContext?.title}
          onSelect={handleLibraryFolderPicked}
          onClose={() => setLibraryPickerTarget(null)}
        />
      )}

      {/* Side-by-Side Photo Comparison Modal */}
      <CompareSelectedModal
        isOpen={compareAssets !== null && compareAssets.length > 0}
        assets={compareAssets ?? []}
        mode="inbox"
        stagedTrashIds={stagedTrashIds}
        onClose={() => setCompareAssets(null)}
        onOpenAsset={(asset, list) => {
          setCompareAssets(null);
          onOpenAsset(asset, list);
        }}
        onPickWinner={handleComparePickWinner}
        onStageTrashIds={handleCompareStageTrashIds}
        onAskAiPickBest={onOpenCloudApproval ? handleCompareAskAiPickBest : undefined}
        onSynthesizeBestTake={onOpenCloudApproval ? handleCompareSynthesizeBestTake : undefined}
      />
    </div>
  );
}
