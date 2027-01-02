import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Calendar,
  Check,
  ChevronDown,
  ChevronRight,
  Columns2,
  FileCode2,
  Film,
  Flag,
  Folder,
  FolderInput,
  FolderOpen,
  FolderPlus,
  HardDrive,
  ImageDown,
  Layers,
  Loader2,
  MapPin,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  RotateCcw,
  Search,
  Share2,
  Sparkles,
  Star,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  folderCoverUrl,
  foldersApi,
  type FolderMatchReason,
  type FolderNode,
  type FolderSearchHit,
  type FolderSort,
  getFolderAssets,
  getFolderTree,
  type LibraryFolderRoot,
  type MoveUndoEntry,
} from '../api/folders';
import type { AssetFlag, AssetSummary, CollectionOut } from '../api/types';
import type { BatchDeleteTarget } from '../components/BatchDeleteModal';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { LibraryFolderPickerModal } from '../components/LibraryFolderPickerModal';
import { StarRatingBadge } from '../components/StarRatingBadge';
import { formatCaptureShortDate } from '../utils/captureDate';

export interface FoldersViewProps {
  onOpenAsset?: (asset: AssetSummary, loadedAssets: AssetSummary[]) => void;
  onOpenLoupeWithAssets?: (assets: AssetSummary[], index: number) => void;
  onOpenSettings?: (tab?: number) => void;
  initialLibraryId?: number | null;
  initialFolderPath?: string | null;
  onConsumedInitialFolder?: () => void;
  manualCollections?: CollectionOut[];
  onBatchExportAssets?: (assets: AssetSummary[]) => void;
  onBulkExportXmp?: (assetIds: number[]) => void;
  onBulkRetag?: (assetIds: number[]) => Promise<void> | void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
  onDeleteAssets?: (target: BatchDeleteTarget) => void;
  refreshSignal?: number;
}

interface FolderSelection {
  libraryId: number;
  folderPath: string;
}

interface FilteredTreeResult {
  libraries: LibraryFolderRoot[];
  autoExpandedKeys: Set<string>;
}

const PAGE_LIMIT = 80;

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

function isFolderWithinScope(
  targetLibId: number,
  targetPath: string,
  currentSelection: FolderSelection | null,
  includeSubfolders: boolean,
): boolean {
  if (!currentSelection) return false;
  if (targetLibId !== currentSelection.libraryId) return false;
  const normTarget = normalizeFolderPath(targetPath);
  const normCurrent = normalizeFolderPath(currentSelection.folderPath);
  if (normTarget === normCurrent) return true;
  if (!includeSubfolders) return false;
  if (normCurrent === '') return true;
  return normTarget.startsWith(`${normCurrent}/`);
}

function nodeKey(libraryId: number, folderPath: string): string {
  return `${libraryId}:${folderPath}`;
}

function ancestorPaths(folderPath: string): string[] {
  if (!folderPath) return [''];
  const parts = folderPath.split('/');
  const out = [''];
  for (let i = 0; i < parts.length; i += 1) {
    out.push(parts.slice(0, i + 1).join('/'));
  }
  return out;
}

function findFolderNode(children: FolderNode[], targetPath: string): FolderNode | null {
  for (const child of children) {
    if (child.path === targetPath) return child;
    if (targetPath.startsWith(`${child.path}/`)) {
      const found = findFolderNode(child.children, targetPath);
      if (found) return found;
    }
  }
  return null;
}

function filterFolderTree(libraries: LibraryFolderRoot[], rawQuery: string): FilteredTreeResult {
  const query = rawQuery.trim().toLowerCase();
  const autoExpandedKeys = new Set<string>();
  if (!query) {
    return { libraries, autoExpandedKeys };
  }

  const filterNode = (libraryId: number, node: FolderNode): FolderNode | null => {
    const selfMatch =
      node.name.toLowerCase().includes(query) || node.path.toLowerCase().includes(query);
    if (selfMatch) {
      return node;
    }
    const matchedChildren: FolderNode[] = [];
    for (const child of node.children) {
      const kept = filterNode(libraryId, child);
      if (kept) matchedChildren.push(kept);
    }
    if (matchedChildren.length > 0) {
      autoExpandedKeys.add(nodeKey(libraryId, node.path));
      return { ...node, children: matchedChildren };
    }
    return null;
  };

  const filteredLibs: LibraryFolderRoot[] = [];
  for (const lib of libraries) {
    const libMatch = lib.library_name.toLowerCase().includes(query);
    if (libMatch) {
      autoExpandedKeys.add(nodeKey(lib.library_id, ''));
      filteredLibs.push(lib);
      continue;
    }
    const matchedChildren: FolderNode[] = [];
    for (const child of lib.children) {
      const kept = filterNode(lib.library_id, child);
      if (kept) matchedChildren.push(kept);
    }
    if (matchedChildren.length > 0) {
      autoExpandedKeys.add(nodeKey(lib.library_id, ''));
      filteredLibs.push({ ...lib, children: matchedChildren });
    }
  }

  return { libraries: filteredLibs, autoExpandedKeys };
}

function formatDuration(sec?: number | null): string {
  if (sec === undefined || sec === null || !Number.isFinite(sec)) return 'VIDEO';
  const total = Math.max(0, Math.round(sec));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

function formatShortDate(iso: string | null): string {
  return formatCaptureShortDate(iso) || (iso ? iso.slice(0, 10) : '');
}

function placeholderBg(color: string | null): string {
  if (color && /^#[0-9a-fA-F]{3,8}$/.test(color.trim())) {
    return color.trim();
  }
  return 'var(--mm-bg-elevated)';
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function normalizeFolderPath(raw: string | null | undefined): string {
  if (!raw) return '';
  return raw.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

function estimateGridColumns(gridEl: HTMLElement | null): number {
  if (gridEl && gridEl.children.length > 1) {
    const firstRect = (gridEl.children[0] as HTMLElement).getBoundingClientRect();
    if (firstRect.width > 0) {
      let cols = 1;
      for (let i = 1; i < gridEl.children.length; i += 1) {
        const rect = (gridEl.children[i] as HTMLElement).getBoundingClientRect();
        if (Math.abs(rect.top - firstRect.top) < 4) {
          cols += 1;
        } else {
          break;
        }
      }
      if (cols >= 1) return cols;
    }
  }
  const w = typeof window !== 'undefined' ? window.innerWidth : 1024;
  if (w >= 1280) return 6;
  if (w >= 1024) return 5;
  if (w >= 768) return 4;
  if (w >= 640) return 3;
  return 2;
}

export function FoldersView({
  onOpenAsset,
  onOpenLoupeWithAssets,
  onOpenSettings,
  initialLibraryId = null,
  initialFolderPath = null,
  onConsumedInitialFolder,
  manualCollections = [],
  onBatchExportAssets,
  onBulkExportXmp,
  onBulkRetag,
  onShareAssets,
  onSetLocation,
  onEditDate,
  onOpenCloudApproval,
  onCompareAssets,
  onDeleteAssets,
  refreshSignal = 0,
}: FoldersViewProps) {
  const [libraries, setLibraries] = useState<LibraryFolderRoot[]>([]);
  const [loadingTree, setLoadingTree] = useState(true);
  const [treeError, setTreeError] = useState<string | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [treeFilter, setTreeFilter] = useState('');
  const [folderSearchHits, setFolderSearchHits] = useState<FolderSearchHit[]>([]);
  const [searchingFolders, setSearchingFolders] = useState(false);
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(() => new Set());
  const [selection, setSelection] = useState<FolderSelection | null>(null);
  const [localRefreshSeq, setLocalRefreshSeq] = useState(0);

  const [includeSubfolders, setIncludeSubfolders] = useState(true);
  const [sort, setSort] = useState<FolderSort>('newest');
  const [flagFilter, setFlagFilter] = useState<'all' | 'pick' | 'reject'>('all');

  const [assets, setAssets] = useState<AssetSummary[]>([]);
  const [totalAssets, setTotalAssets] = useState(0);
  const [rejectedCount, setRejectedCount] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [loadingAssets, setLoadingAssets] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [assetsError, setAssetsError] = useState<string | null>(null);

  // Keyboard focus & multi-select state
  const [focusedIndex, setFocusedIndex] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const [lastClickedIndex, setLastClickedIndex] = useState<number | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkFeedback, setBulkFeedback] = useState<string | null>(null);
  const [bulkCollectionOpen, setBulkCollectionOpen] = useState(false);
  const [fetchedCollections, setFetchedCollections] = useState<CollectionOut[] | null>(null);

  // Move to Folder modal + HTML5 Drag-and-Drop + 1-click Undo toast
  const [movePickerAssetIds, setMovePickerAssetIds] = useState<number[] | null>(null);
  const [movingBusy, setMovingBusy] = useState(false);
  const [draggedAssetIds, setDraggedAssetIds] = useState<number[]>([]);
  const draggedAssetIdsRef = useRef<number[]>([]);
  const [dragOverTarget, setDragOverTarget] = useState<{
    libraryId: number;
    folderPath: string;
    label: string;
  } | null>(null);
  const [moveToast, setMoveToast] = useState<{
    id: number;
    tone: 'success' | 'warning' | 'error';
    message: string;
    undoEntries?: MoveUndoEntry[];
  } | null>(null);
  const moveToastTimerRef = useRef<number | null>(null);

  const gridRef = useRef<HTMLDivElement | null>(null);
  const loadMoreSentinelRef = useRef<HTMLDivElement | null>(null);
  const assetReqIdRef = useRef(0);
  const consumedInitialKeyRef = useRef<string | null>(null);
  const initialLibraryIdRef = useRef(initialLibraryId);
  const initialFolderPathRef = useRef(initialFolderPath);
  initialLibraryIdRef.current = initialLibraryId;
  initialFolderPathRef.current = initialFolderPath;

  const loadTree = useCallback(async () => {
    setLoadingTree(true);
    setTreeError(null);
    try {
      const res = await getFolderTree();
      const libs = res.libraries ?? [];
      setLibraries(libs);

      const hasInitialTarget =
        initialLibraryIdRef.current != null || initialFolderPathRef.current != null;
      const targetPath = normalizeFolderPath(initialFolderPathRef.current);
      const targetLib =
        (initialLibraryIdRef.current != null
          ? libs.find((l) => l.library_id === initialLibraryIdRef.current)
          : null) ?? libs[0];

      setExpandedKeys((prev) => {
        const next = new Set(prev);
        for (const lib of libs) {
          next.add(nodeKey(lib.library_id, ''));
        }
        if (hasInitialTarget && targetLib) {
          for (const anc of ancestorPaths(targetPath)) {
            next.add(nodeKey(targetLib.library_id, anc));
          }
        }
        return next;
      });

      setSelection((prev) => {
        if (hasInitialTarget && targetLib) {
          return { libraryId: targetLib.library_id, folderPath: targetPath };
        }
        if (prev && libs.some((l) => l.library_id === prev.libraryId)) {
          return prev;
        }
        const first = libs[0];
        return first ? { libraryId: first.library_id, folderPath: '' } : null;
      });
    } catch (err) {
      if (!isAbortError(err)) {
        setTreeError(err instanceof Error ? err.message : 'Failed to load folder tree');
      }
    } finally {
      setLoadingTree(false);
    }
  }, []);

  useEffect(() => {
    void loadTree();
  }, [loadTree, refreshSignal]);

  useEffect(() => {
    return () => {
      if (moveToastTimerRef.current !== null) {
        window.clearTimeout(moveToastTimerRef.current);
      }
    };
  }, []);

  // Debounced multi-token + semantic folder search via foldersApi.searchFolders
  useEffect(() => {
    const q = treeFilter.trim();
    if (q.length < 2) {
      setFolderSearchHits([]);
      setSearchingFolders(false);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setSearchingFolders(true);
      void foldersApi
        .searchFolders(q, { limit: 25, signal: controller.signal })
        .then((res) => {
          if (!controller.signal.aborted) {
            setFolderSearchHits(res.items ?? []);
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            setFolderSearchHits([]);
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
  }, [treeFilter]);

  const showMoveToast = useCallback(
    (
      tone: 'success' | 'warning' | 'error',
      message: string,
      undoEntries?: MoveUndoEntry[],
    ) => {
      setMoveToast({ id: Date.now(), tone, message, undoEntries });
      if (moveToastTimerRef.current !== null) {
        window.clearTimeout(moveToastTimerRef.current);
      }
      moveToastTimerRef.current = window.setTimeout(() => {
        setMoveToast(null);
        moveToastTimerRef.current = null;
      }, undoEntries && undoEntries.length > 0 ? 12000 : 5000);
    },
    [],
  );

  // Clear stale selection whenever an external refresh (e.g. batch delete) triggers
  useEffect(() => {
    if (refreshSignal > 0) {
      setSelectedIds(new Set());
      setLastClickedIndex(null);
      setBulkFeedback(null);
    }
  }, [refreshSignal]);

  // Fetch first page whenever selection, includeSubfolders, sort, flagFilter, or refresh changes
  useEffect(() => {
    if (!selection) {
      setAssets([]);
      setTotalAssets(0);
      setRejectedCount(0);
      setHasMore(false);
      setNextOffset(null);
      setLoadingAssets(false);
      return;
    }

    const reqId = ++assetReqIdRef.current;
    const controller = new AbortController();
    setLoadingAssets(true);
    setAssetsError(null);

    getFolderAssets(
      {
        library_id: selection.libraryId,
        folder_path: selection.folderPath,
        include_subfolders: includeSubfolders,
        sort,
        ...(flagFilter !== 'all' ? { flag: flagFilter } : {}),
        limit: PAGE_LIMIT,
        offset: 0,
      },
      controller.signal,
    )
      .then((res) => {
        if (reqId !== assetReqIdRef.current) return;
        setAssets(res.items ?? []);
        setTotalAssets(res.total ?? 0);
        setRejectedCount(res.rejected_count ?? 0);
        setHasMore(Boolean(res.has_more));
        setNextOffset(res.next_offset ?? null);
      })
      .catch((err) => {
        if (isAbortError(err) || reqId !== assetReqIdRef.current) return;
        setAssets([]);
        setTotalAssets(0);
        setRejectedCount(0);
        setHasMore(false);
        setNextOffset(null);
        setAssetsError(err instanceof Error ? err.message : 'Failed to load folder photos');
      })
      .finally(() => {
        if (reqId === assetReqIdRef.current) {
          setLoadingAssets(false);
        }
      });

    return () => controller.abort();
  }, [selection, includeSubfolders, sort, flagFilter, refreshSignal, localRefreshSeq]);

  const handleLoadMore = useCallback(async () => {
    if (!selection || !hasMore || nextOffset === null || loadingMore || loadingAssets) {
      return;
    }
    const reqId = assetReqIdRef.current;
    setLoadingMore(true);
    try {
      const res = await getFolderAssets({
        library_id: selection.libraryId,
        folder_path: selection.folderPath,
        include_subfolders: includeSubfolders,
        sort,
        ...(flagFilter !== 'all' ? { flag: flagFilter } : {}),
        limit: PAGE_LIMIT,
        offset: nextOffset,
      });
      if (reqId !== assetReqIdRef.current) return;
      setAssets((prev) => {
        const seen = new Set(prev.map((a) => a.id));
        const merged = [...prev];
        for (const item of res.items ?? []) {
          if (!seen.has(item.id)) {
            merged.push(item);
          }
        }
        return merged;
      });
      setTotalAssets(res.total ?? 0);
      if (typeof res.rejected_count === 'number') {
        setRejectedCount(res.rejected_count);
      }
      setHasMore(Boolean(res.has_more));
      setNextOffset(res.next_offset ?? null);
    } catch (err) {
      if (!isAbortError(err) && reqId === assetReqIdRef.current) {
        setAssetsError(err instanceof Error ? err.message : 'Failed to load more photos');
      }
    } finally {
      if (reqId === assetReqIdRef.current) {
        setLoadingMore(false);
      }
    }
  }, [selection, hasMore, nextOffset, loadingMore, loadingAssets, includeSubfolders, sort, flagFilter]);

  // Auto-load next page when scrolling to bottom sentinel
  useEffect(() => {
    const sentinel = loadMoreSentinelRef.current;
    if (!sentinel || !hasMore || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void handleLoadMore();
        }
      },
      { rootMargin: '240px' },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, handleLoadMore]);

  const { libraries: filteredLibraries, autoExpandedKeys } = useMemo(
    () => filterFolderTree(libraries, treeFilter),
    [libraries, treeFilter],
  );

  const selectedLibrary = useMemo(
    () => (selection ? libraries.find((l) => l.library_id === selection.libraryId) ?? null : null),
    [libraries, selection],
  );

  const selectedFolderNode = useMemo(() => {
    if (!selectedLibrary || !selection || !selection.folderPath) return null;
    return findFolderNode(selectedLibrary.children, selection.folderPath);
  }, [selectedLibrary, selection]);

  const currentSubfolders: FolderNode[] = useMemo(() => {
    if (!selectedLibrary || !selection) return [];
    if (!selection.folderPath) return selectedLibrary.children;
    return selectedFolderNode?.children ?? [];
  }, [selectedLibrary, selection, selectedFolderNode]);

  const breadcrumbs = useMemo(() => {
    if (!selectedLibrary || !selection) return [];
    const items: Array<{ label: string; path: string }> = [
      { label: selectedLibrary.library_name, path: '' },
    ];
    if (selection.folderPath) {
      const parts = selection.folderPath.split('/');
      parts.forEach((part, idx) => {
        items.push({
          label: part,
          path: parts.slice(0, idx + 1).join('/'),
        });
      });
    }
    return items;
  }, [selectedLibrary, selection]);

  const toggleExpand = useCallback((key: string) => {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  }, []);

  const navigateToFolder = useCallback((libraryId: number, folderPath: string) => {
    setSelection({ libraryId, folderPath });
    setFlagFilter('all');
    setFocusedIndex(null);
    setSelectedIds(new Set());
    setLastClickedIndex(null);
    setBulkCollectionOpen(false);
    setBulkFeedback(null);
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      for (const anc of ancestorPaths(folderPath)) {
        next.add(nodeKey(libraryId, anc));
      }
      return next;
    });
  }, []);

  // Deep-link to exact folder (e.g. from Loupe "Show in Folders")
  useEffect(() => {
    if (libraries.length === 0) return;
    if (initialLibraryId == null && initialFolderPath == null) {
      consumedInitialKeyRef.current = null;
      return;
    }
    const normalizedPath = normalizeFolderPath(initialFolderPath);
    const key = `${initialLibraryId ?? 'any'}:${normalizedPath}`;
    if (consumedInitialKeyRef.current === key) return;
    consumedInitialKeyRef.current = key;

    const targetLib =
      (initialLibraryId != null
        ? libraries.find((l) => l.library_id === initialLibraryId)
        : null) ?? libraries[0];
    if (!targetLib) return;

    navigateToFolder(targetLib.library_id, normalizedPath);
    onConsumedInitialFolder?.();
  }, [libraries, initialLibraryId, initialFolderPath, navigateToFolder, onConsumedInitialFolder]);

  const handleOpenPhoto = useCallback(
    (asset: AssetSummary, index: number) => {
      onOpenAsset?.(asset, assets);
      onOpenLoupeWithAssets?.(assets, index);
    },
    [assets, onOpenAsset, onOpenLoupeWithAssets],
  );

  // Keyboard grid navigation (h/j/k/l, Arrow keys, Enter, Escape, Ctrl+Backspace delete)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target)) return;
      if ((e.ctrlKey || e.metaKey) && e.key === 'Backspace' && onDeleteAssets) {
        if (selectedIds.size > 0) {
          e.preventDefault();
          const chosen = assets.filter((a) => selectedIds.has(a.id));
          onDeleteAssets({
            kind: 'selection',
            assetIds: Array.from(selectedIds),
            loadedAssets: chosen,
          });
          return;
        }
        if (selection && rejectedCount > 0) {
          e.preventDefault();
          const label = selection.folderPath || selectedLibrary?.library_name || 'Folder';
          onDeleteAssets({
            kind: 'rejected',
            libraryId: selection.libraryId,
            folderPath: selection.folderPath,
            includeSubfolders,
            scopeLabel: `Rejected in ${label}`,
          });
          return;
        }
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === 'Escape' && selectedIds.size > 0) {
        setSelectedIds(new Set());
        setLastClickedIndex(null);
        setBulkCollectionOpen(false);
        return;
      }
      if (assets.length === 0) return;

      const cols = estimateGridColumns(gridRef.current);
      if (e.key === 'l' || e.key === 'ArrowRight') {
        e.preventDefault();
        setFocusedIndex((prev) => (prev === null ? 0 : Math.min(assets.length - 1, prev + 1)));
      } else if (e.key === 'h' || e.key === 'ArrowLeft') {
        e.preventDefault();
        setFocusedIndex((prev) => (prev === null ? 0 : Math.max(0, prev - 1)));
      } else if (e.key === 'j' || e.key === 'ArrowDown') {
        e.preventDefault();
        setFocusedIndex((prev) => (prev === null ? 0 : Math.min(assets.length - 1, prev + cols)));
      } else if (e.key === 'k' || e.key === 'ArrowUp') {
        e.preventDefault();
        setFocusedIndex((prev) => (prev === null ? 0 : Math.max(0, prev - cols)));
      } else if (e.key === 'Enter' && focusedIndex !== null) {
        const target = assets[focusedIndex];
        if (target) {
          e.preventDefault();
          handleOpenPhoto(target, focusedIndex);
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    assets,
    focusedIndex,
    handleOpenPhoto,
    selectedIds,
    onDeleteAssets,
    selection,
    rejectedCount,
    selectedLibrary,
    includeSubfolders,
  ]);

  useEffect(() => {
    if (focusedIndex === null || !gridRef.current) return;
    const tile = gridRef.current.children[focusedIndex] as HTMLElement | undefined;
    if (tile && typeof tile.scrollIntoView === 'function') {
      tile.scrollIntoView({ block: 'nearest' });
    }
  }, [focusedIndex]);

  const toggleAssetSelected = useCallback(
    (idx: number, shiftKey: boolean) => {
      const target = assets[idx];
      if (!target) return;
      setSelectedIds((prev) => {
        const next = new Set(prev);
        if (shiftKey) {
          const anchor = lastClickedIndex ?? focusedIndex ?? idx;
          const lo = Math.max(0, Math.min(anchor, idx));
          const hi = Math.min(assets.length - 1, Math.max(anchor, idx));
          for (let i = lo; i <= hi; i += 1) {
            const a = assets[i];
            if (a) next.add(a.id);
          }
        } else if (next.has(target.id)) {
          next.delete(target.id);
        } else {
          next.add(target.id);
        }
        return next;
      });
      setLastClickedIndex(idx);
      setFocusedIndex(idx);
      setBulkFeedback(null);
    },
    [assets, lastClickedIndex, focusedIndex],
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

  const runBulkPatch = async (patch: { rating?: number; flag?: AssetFlag }, label: string) => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      await Promise.all(ids.map((id) => apiClient.patchAsset(id, patch)));
      const idSet = new Set(ids);
      let deltaRejected = 0;
      setAssets((prev) =>
        prev.map((a) => {
          if (!idSet.has(a.id)) return a;
          if (patch.flag !== undefined) {
            const wasRejected = a.flag === 'reject';
            const nowRejected = patch.flag === 'reject';
            if (!wasRejected && nowRejected) deltaRejected += 1;
            else if (wasRejected && !nowRejected) deltaRejected -= 1;
          }
          return {
            ...a,
            ...(patch.rating !== undefined ? { rating: patch.rating } : {}),
            ...(patch.flag !== undefined ? { flag: patch.flag } : {}),
          };
        }),
      );
      if (deltaRejected !== 0) {
        setRejectedCount((c) => Math.max(0, c + deltaRejected));
      }
      setBulkFeedback(`${label} (${ids.length})`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkAddToCollection = async (col: CollectionOut) => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkCollectionOpen(false);
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      await apiClient.addCollectionItems(col.id, ids);
      setBulkFeedback(`Added ${ids.length} to "${col.name}"`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkExportXmp = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    if (onBulkExportXmp) {
      onBulkExportXmp(ids);
      return;
    }
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await apiClient.exportXmp({ asset_ids: ids, mode: 'export_bundle' });
      setBulkFeedback(`Exported ${res.exported_count} .xmp`);
    } catch (err) {
      setBulkFeedback(`Export failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkRetag = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkRetag) {
        await onBulkRetag(ids);
      } else {
        await Promise.all(ids.map((id) => apiClient.retagAssetVlm(id)));
      }
      setBulkFeedback(`Queued ${ids.length} for re-tag`);
    } catch (err) {
      setBulkFeedback(`Re-tag failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const executeMoveAssets = useCallback(
    async (
      assetIds: number[],
      targetLibraryId: number,
      targetFolderPath: string,
      createFolder: boolean,
    ) => {
      if (assetIds.length === 0 || movingBusy) return;
      const cleanedTarget = normalizeFolderPath(targetFolderPath);
      setMovingBusy(true);
      try {
        const res = await foldersApi.moveAssetsToFolder({
          asset_ids: assetIds,
          target_library_id: targetLibraryId,
          target_folder_path: cleanedTarget,
          create_folder: createFolder,
          move_companions: true,
        });

        const movedPrimaryIds = new Set(
          (res.moved ?? []).map((m) => m.asset_id),
        );
        const staysInView = isFolderWithinScope(
          targetLibraryId,
          cleanedTarget,
          selection,
          includeSubfolders,
        );

        if (movedPrimaryIds.size > 0 && !staysInView) {
          setAssets((prev) => prev.filter((a) => !movedPrimaryIds.has(a.id)));
          setTotalAssets((prev) => Math.max(0, prev - movedPrimaryIds.size));
        }

        if (movedPrimaryIds.size > 0) {
          setSelectedIds((prev) => {
            const next = new Set(prev);
            for (const id of movedPrimaryIds) next.delete(id);
            return next;
          });
        }

        void loadTree();

        const targetLibName =
          libraries.find((l) => l.library_id === targetLibraryId)?.library_name ?? 'Library';
        const destLabel = cleanedTarget || `${targetLibName} (Root)`;

        if (res.failed_count > 0) {
          const firstErr = res.errors?.[0]?.error;
          showMoveToast(
            'warning',
            `Moved ${res.moved_count} photo${res.moved_count === 1 ? '' : 's'} to ${destLabel}; ${res.failed_count} failed${firstErr ? ` (${firstErr})` : ''}.`,
            res.undo && res.undo.length > 0 ? res.undo : undefined,
          );
        } else if (res.moved_count > 0) {
          showMoveToast(
            'success',
            `Moved ${res.moved_count} photo${res.moved_count === 1 ? '' : 's'} to ${destLabel}.`,
            res.undo && res.undo.length > 0 ? res.undo : undefined,
          );
        } else {
          showMoveToast(
            'warning',
            res.skipped_count > 0
              ? `${res.skipped_count} photo${res.skipped_count === 1 ? ' is' : 's are'} already in ${destLabel}.`
              : 'No photos were moved.',
          );
        }
      } catch (err) {
        showMoveToast(
          'error',
          `Move failed: ${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setMovingBusy(false);
      }
    },
    [includeSubfolders, libraries, loadTree, movingBusy, selection, showMoveToast],
  );

  const handleUndoMove = useCallback(
    async (undoEntries: MoveUndoEntry[]) => {
      if (undoEntries.length === 0 || movingBusy) return;
      setMovingBusy(true);
      try {
        const grouped = new Map<
          string,
          { libraryId: number; dirPath: string; assetIds: number[] }
        >();
        for (const entry of undoEntries) {
          const dir = normalizeFolderPath(entry.old_dir_path);
          const key = `${entry.old_library_id}:${dir}`;
          const existing = grouped.get(key);
          if (existing) {
            existing.assetIds.push(entry.asset_id);
          } else {
            grouped.set(key, {
              libraryId: entry.old_library_id,
              dirPath: dir,
              assetIds: [entry.asset_id],
            });
          }
        }

        let restoredTotal = 0;
        for (const group of grouped.values()) {
          const res = await foldersApi.moveAssetsToFolder({
            asset_ids: group.assetIds,
            target_library_id: group.libraryId,
            target_folder_path: group.dirPath,
            create_folder: true,
            move_companions: true,
          });
          restoredTotal += res.moved_count;
        }

        void loadTree();
        setLocalRefreshSeq((n) => n + 1);
        showMoveToast(
          'success',
          `Restored ${restoredTotal} photo${restoredTotal === 1 ? '' : 's'} to original folder.`,
        );
      } catch (err) {
        showMoveToast(
          'error',
          `Undo move failed: ${err instanceof Error ? err.message : String(err)}`,
        );
      } finally {
        setMovingBusy(false);
      }
    },
    [loadTree, movingBusy, showMoveToast],
  );

  const parseDroppedAssetIds = useCallback((e: React.DragEvent): number[] => {
    if (draggedAssetIdsRef.current.length > 0) {
      return [...draggedAssetIdsRef.current];
    }
    try {
      const raw = e.dataTransfer?.getData('application/x-mirrormere-assets');
      if (raw) {
        const parsed = JSON.parse(raw) as unknown;
        if (Array.isArray(parsed)) {
          return parsed
            .map((v) => Number(v))
            .filter((n) => Number.isInteger(n) && n > 0);
        }
      }
    } catch {
      // ignore malformed drop payload
    }
    return [];
  }, []);

  const isExpanded = (key: string): boolean =>
    expandedKeys.has(key) || autoExpandedKeys.has(key);

  const renderFolderTreeNode = (libraryId: number, node: FolderNode, depth: number) => {
    const key = nodeKey(libraryId, node.path);
    const hasChildren = node.children.length > 0;
    const expanded = isExpanded(key);
    const active =
      selection?.libraryId === libraryId && selection?.folderPath === node.path;
    const isDropTarget =
      dragOverTarget?.libraryId === libraryId && dragOverTarget?.folderPath === node.path;
    const dragCount = Math.max(1, draggedAssetIds.length || draggedAssetIdsRef.current.length);

    return (
      <div key={key} role="treeitem" aria-expanded={hasChildren ? expanded : undefined}>
        <div
          data-testid={`tree-drop-target-${libraryId}-${node.path}`}
          data-drag-over={isDropTarget ? 'true' : 'false'}
          onDragOver={(e) => {
            e.preventDefault();
            if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
            setDragOverTarget((prev) =>
              prev && prev.libraryId === libraryId && prev.folderPath === node.path
                ? prev
                : { libraryId, folderPath: node.path, label: node.name },
            );
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
              setDragOverTarget((prev) =>
                prev && prev.libraryId === libraryId && prev.folderPath === node.path
                  ? null
                  : prev,
              );
            }
          }}
          onDrop={(e) => {
            e.preventDefault();
            const ids = parseDroppedAssetIds(e);
            draggedAssetIdsRef.current = [];
            setDraggedAssetIds([]);
            setDragOverTarget(null);
            if (ids.length > 0) {
              void executeMoveAssets(ids, libraryId, node.path, false);
            }
          }}
          style={{ paddingLeft: `${depth * 14 + 6}px` }}
          className={`group flex flex-col pr-2 py-1 text-xs mm-radius border transition-colors ${
            isDropTarget
              ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-fg)]'
              : active
                ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-transparent text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
          }`}
        >
          <div className="flex items-center gap-1">
            {hasChildren ? (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  toggleExpand(key);
                }}
                aria-label={expanded ? `Collapse ${node.name}` : `Expand ${node.name}`}
                data-testid={`tree-toggle-${libraryId}-${node.path}`}
                className="w-4 h-4 shrink-0 flex items-center justify-center text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded"
              >
                {expanded ? (
                  <ChevronDown className="w-3.5 h-3.5" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5" />
                )}
              </button>
            ) : (
              <span className="w-4 h-4 shrink-0" aria-hidden="true" />
            )}

            <button
              type="button"
              onClick={() => navigateToFolder(libraryId, node.path)}
              aria-current={active ? 'page' : undefined}
              data-testid={`tree-node-${libraryId}-${node.path}`}
              title={node.path}
              className="flex-1 min-w-0 flex items-center gap-1.5 text-left"
            >
              {active || (hasChildren && expanded) ? (
                <FolderOpen className="w-3.5 h-3.5 shrink-0 text-[var(--mm-accent)]" />
              ) : (
                <Folder className="w-3.5 h-3.5 shrink-0 text-[var(--mm-fg-muted)]" />
              )}
              <span className="truncate">{node.name}</span>
            </button>

            <span className="shrink-0 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
              {node.total_count.toLocaleString()}
            </span>
          </div>

          {isDropTarget && (
            <div
              data-testid="folder-drop-indicator"
              className="mt-1 ml-5 px-1.5 py-0.5 text-[10px] font-medium bg-[var(--mm-accent)] text-[#11121a] rounded truncate"
            >
              Drop to move {dragCount} {dragCount === 1 ? 'photo' : 'photos'} into {node.name}
            </div>
          )}
        </div>

        {hasChildren && expanded && (
          <div role="group">
            {node.children.map((child) => renderFolderTreeNode(libraryId, child, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  if (!loadingTree && libraries.length === 0 && !treeError) {
    return (
      <div className="h-full w-full flex items-center justify-center p-6 bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <div className="max-w-md w-full border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 p-6 mm-radius text-center space-y-4">
          <div className="w-11 h-11 mx-auto rounded-full bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/40 flex items-center justify-center">
            <Folder className="w-5 h-5 text-[var(--mm-accent)]" />
          </div>
          <div className="space-y-1.5">
            <h1 className="text-base font-semibold">No Photo Folders Configured</h1>
            <p className="text-xs text-[var(--mm-fg-muted)] leading-relaxed">
              Add a photo library in Settings to browse your exact on-disk folder hierarchy
              read-only.
            </p>
          </div>
          {onOpenSettings && (
            <button
              type="button"
              onClick={() => onOpenSettings(0)}
              className="inline-flex items-center gap-2 px-4 py-2 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 transition-opacity mm-radius"
            >
              <FolderPlus className="w-4 h-4" />
              <span>Add Photo Folder</span>
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      data-testid="folders-view"
      className="flex h-full w-full overflow-hidden bg-[var(--mm-bg)] text-[var(--mm-fg)]"
    >
      {/* Left Folder Tree Sidebar */}
      {sidebarOpen && (
        <aside
          aria-label="Folder tree"
          data-testid="folders-tree-panel"
          className="w-[272px] shrink-0 h-full border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 flex flex-col select-none"
        >
          <div className="shrink-0 h-11 px-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 min-w-0">
              <Folder className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
              <span className="text-xs font-semibold tracking-tight truncate">Folders</span>
            </div>
            <button
              type="button"
              onClick={() => void loadTree()}
              title="Refresh folder tree"
              aria-label="Refresh folder tree"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60 mm-radius transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loadingTree ? 'animate-spin' : ''}`} />
            </button>
          </div>

          {/* Tree Quick Filter */}
          <div className="shrink-0 p-2 border-b border-[var(--mm-border)]/70">
            <div className="relative flex items-center">
              <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2 pointer-events-none" />
              <input
                type="text"
                value={treeFilter}
                onChange={(e) => setTreeFilter(e.target.value)}
                placeholder="Filter folders..."
                aria-label="Filter folders"
                data-testid="folders-filter-input"
                className="w-full h-7 pl-7 pr-6 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
              />
              {treeFilter && (
                <button
                  type="button"
                  onClick={() => setTreeFilter('')}
                  aria-label="Clear folder filter"
                  className="absolute right-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>
          </div>

          {/* Scrollable Folder Tree */}
          <div
            role="tree"
            aria-label="Library folders"
            className="flex-1 overflow-y-auto overflow-x-hidden p-1.5 space-y-1"
          >
            {/* Multi-token + Semantic Search Matches */}
            {treeFilter.trim().length >= 2 && (searchingFolders || folderSearchHits.length > 0) && (
              <div
                data-testid="folders-search-results"
                className="mb-2 pb-2 border-b border-[var(--mm-border)]/70 space-y-1"
              >
                <div className="px-1.5 py-0.5 flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  <span className="inline-flex items-center gap-1">
                    <Sparkles className="w-3 h-3 text-[var(--mm-accent)]" />
                    <span>Matching Folders ({folderSearchHits.length})</span>
                  </span>
                  {searchingFolders && (
                    <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />
                  )}
                </div>
                {folderSearchHits.map((hit) => {
                  const coverSrc =
                    hit.cover_url ||
                    (hit.cover_asset_id !== null ? folderCoverUrl(hit.cover_asset_id) : null);
                  const active =
                    selection?.libraryId === hit.library_id &&
                    selection?.folderPath === normalizeFolderPath(hit.folder_path);
                  return (
                    <button
                      key={`${hit.library_id}:${hit.folder_path}`}
                      type="button"
                      data-testid={`folder-search-hit-${hit.library_id}-${hit.folder_path}`}
                      onClick={() =>
                        navigateToFolder(hit.library_id, normalizeFolderPath(hit.folder_path))
                      }
                      className={`w-full flex items-center justify-between gap-1.5 px-1.5 py-1.5 text-left border transition-colors mm-radius ${
                        active
                          ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15'
                          : 'border-transparent hover:border-[var(--mm-border)] hover:bg-[var(--mm-bg)]/70'
                      }`}
                    >
                      <div className="flex items-center gap-1.5 min-w-0 flex-1">
                        {coverSrc ? (
                          <img
                            src={coverSrc}
                            alt=""
                            className="w-6 h-6 rounded object-cover shrink-0 border border-[var(--mm-border)]/60"
                          />
                        ) : (
                          <div className="w-6 h-6 rounded bg-[var(--mm-bg)] border border-[var(--mm-border)]/60 flex items-center justify-center shrink-0">
                            <Folder className="w-3 h-3 text-[var(--mm-accent)]" />
                          </div>
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                            {hit.leaf_name || hit.library_name}
                          </div>
                          <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] truncate">
                            {hit.folder_path || hit.library_name}
                          </div>
                        </div>
                      </div>
                      <div className="flex flex-col items-end gap-0.5 shrink-0">
                        <span
                          data-testid={`folder-search-badge-${hit.match_reason}`}
                          className={`px-1 py-0.2 text-[8px] font-semibold uppercase tracking-wide border rounded ${folderMatchBadgeStyle(hit.match_reason)}`}
                        >
                          {hit.match_reason}
                        </span>
                        <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                          {hit.asset_count}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}

            {loadingTree && libraries.length === 0 ? (
              <div className="p-3 space-y-2">
                {Array.from({ length: 6 }).map((_, idx) => (
                  <div
                    key={idx}
                    className="h-6 bg-[var(--mm-bg)]/70 animate-pulse mm-radius"
                  />
                ))}
              </div>
            ) : treeError ? (
              <div className="p-3 text-xs text-[var(--mm-danger)] space-y-2">
                <p>{treeError}</p>
                <button
                  type="button"
                  onClick={() => void loadTree()}
                  className="px-2.5 py-1 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius"
                >
                  Retry
                </button>
              </div>
            ) : filteredLibraries.length === 0 && folderSearchHits.length === 0 && !searchingFolders ? (
              <div
                data-testid="folders-filter-empty"
                className="px-3 py-6 text-center text-xs text-[var(--mm-fg-muted)]"
              >
                No folders match &ldquo;{treeFilter.trim()}&rdquo;
              </div>
            ) : (
              filteredLibraries.map((lib) => {
                const rootKey = nodeKey(lib.library_id, '');
                const hasChildren = lib.children.length > 0;
                const expanded = isExpanded(rootKey);
                const active =
                  selection?.libraryId === lib.library_id && selection?.folderPath === '';
                const isRootDropTarget =
                  dragOverTarget?.libraryId === lib.library_id && dragOverTarget?.folderPath === '';
                const dragCount = Math.max(
                  1,
                  draggedAssetIds.length || draggedAssetIdsRef.current.length,
                );

                return (
                  <div
                    key={rootKey}
                    role="treeitem"
                    aria-expanded={hasChildren ? expanded : undefined}
                  >
                    <div
                      data-testid={`tree-drop-target-${lib.library_id}-root`}
                      data-drag-over={isRootDropTarget ? 'true' : 'false'}
                      onDragOver={(e) => {
                        e.preventDefault();
                        if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
                        setDragOverTarget((prev) =>
                          prev && prev.libraryId === lib.library_id && prev.folderPath === ''
                            ? prev
                            : { libraryId: lib.library_id, folderPath: '', label: lib.library_name },
                        );
                      }}
                      onDragLeave={(e) => {
                        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                          setDragOverTarget((prev) =>
                            prev && prev.libraryId === lib.library_id && prev.folderPath === ''
                              ? null
                              : prev,
                          );
                        }
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        const ids = parseDroppedAssetIds(e);
                        draggedAssetIdsRef.current = [];
                        setDraggedAssetIds([]);
                        setDragOverTarget(null);
                        if (ids.length > 0) {
                          void executeMoveAssets(ids, lib.library_id, '', false);
                        }
                      }}
                      className={`group flex flex-col px-1.5 py-1.5 text-xs font-medium mm-radius border transition-colors ${
                        isRootDropTarget
                          ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-fg)]'
                          : active
                            ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                            : 'border-transparent text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
                      }`}
                    >
                      <div className="flex items-center gap-1">
                        {hasChildren ? (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              toggleExpand(rootKey);
                            }}
                            aria-label={
                              expanded
                                ? `Collapse ${lib.library_name}`
                                : `Expand ${lib.library_name}`
                            }
                            data-testid={`tree-toggle-${lib.library_id}-root`}
                            className="w-4 h-4 shrink-0 flex items-center justify-center text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] rounded"
                          >
                            {expanded ? (
                              <ChevronDown className="w-3.5 h-3.5" />
                            ) : (
                              <ChevronRight className="w-3.5 h-3.5" />
                            )}
                          </button>
                        ) : (
                          <span className="w-4 h-4 shrink-0" aria-hidden="true" />
                        )}

                        <button
                          type="button"
                          onClick={() => navigateToFolder(lib.library_id, '')}
                          aria-current={active ? 'page' : undefined}
                          data-testid={`tree-library-${lib.library_id}`}
                          title={lib.root_path}
                          className="flex-1 min-w-0 flex items-center gap-1.5 text-left"
                        >
                          <HardDrive className="w-3.5 h-3.5 shrink-0 text-[var(--mm-accent)]" />
                          <span className="truncate">{lib.library_name}</span>
                        </button>

                        <span className="shrink-0 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                          {lib.total_count.toLocaleString()}
                        </span>
                      </div>

                      {isRootDropTarget && (
                        <div
                          data-testid="folder-drop-indicator"
                          className="mt-1 ml-5 px-1.5 py-0.5 text-[10px] font-medium bg-[var(--mm-accent)] text-[#11121a] rounded truncate"
                        >
                          Drop to move {dragCount} {dragCount === 1 ? 'photo' : 'photos'} into{' '}
                          {lib.library_name}
                        </div>
                      )}
                    </div>

                    {hasChildren && expanded && (
                      <div role="group" className="mt-0.5 space-y-0.5">
                        {lib.children.map((child) =>
                          renderFolderTreeNode(lib.library_id, child, 1),
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </aside>
      )}

      {/* Right Content Pane */}
      <section className="relative flex-1 min-w-0 h-full flex flex-col overflow-hidden">
        {/* Top Breadcrumb & Controls Bar */}
        <header className="shrink-0 min-h-11 px-3 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-2 select-none">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setSidebarOpen((open) => !open)}
              aria-label={sidebarOpen ? 'Hide folder tree' : 'Show folder tree'}
              title={sidebarOpen ? 'Hide folder tree' : 'Show folder tree'}
              data-testid="toggle-folder-sidebar"
              className="p-1.5 h-7 w-7 flex items-center justify-center border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors shrink-0"
            >
              {sidebarOpen ? (
                <PanelLeftClose className="w-3.5 h-3.5" />
              ) : (
                <PanelLeftOpen className="w-3.5 h-3.5" />
              )}
            </button>

            {/* Clickable Breadcrumbs */}
            <nav
              aria-label="Folder breadcrumb"
              data-testid="folder-breadcrumbs"
              className="flex items-center gap-1 min-w-0 overflow-x-auto text-xs"
            >
              {breadcrumbs.map((crumb, idx) => {
                const isLast = idx === breadcrumbs.length - 1;
                return (
                  <div key={crumb.path || '__root__'} className="flex items-center gap-1 shrink-0">
                    {idx > 0 && (
                      <ChevronRight
                        className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] shrink-0"
                        aria-hidden="true"
                      />
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        if (selectedLibrary) {
                          navigateToFolder(selectedLibrary.library_id, crumb.path);
                        }
                      }}
                      aria-current={isLast ? 'location' : undefined}
                      className={`px-1.5 py-0.5 mm-radius transition-colors max-w-[200px] truncate ${
                        isLast
                          ? 'font-semibold text-[var(--mm-fg)] bg-[var(--mm-bg)]/80 border border-[var(--mm-border)]/70'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
                      }`}
                    >
                      {crumb.label}
                    </button>
                  </div>
                );
              })}
            </nav>

            {selection && (
              <span
                data-testid="folder-photo-count"
                className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0 pl-1"
              >
                {totalAssets.toLocaleString()} {totalAssets === 1 ? 'photo' : 'photos'}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0 flex-wrap">
            {/* Folder Flag Filter Pills */}
            {selection && (
              <div
                role="group"
                aria-label="Filter folder photos by flag"
                className="inline-flex items-center gap-0.5 p-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
              >
                <button
                  type="button"
                  data-testid="folder-filter-all"
                  onClick={() => {
                    setFlagFilter('all');
                    setSelectedIds(new Set());
                  }}
                  className={`px-2 h-6 text-[11px] font-medium mm-radius transition-colors ${
                    flagFilter === 'all'
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  All
                </button>
                <button
                  type="button"
                  data-testid="folder-filter-pick"
                  onClick={() => {
                    setFlagFilter('pick');
                    setSelectedIds(new Set());
                  }}
                  className={`px-2 h-6 text-[11px] font-medium mm-radius transition-colors ${
                    flagFilter === 'pick'
                      ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  Picks
                </button>
                <button
                  type="button"
                  data-testid="folder-filter-reject"
                  onClick={() => {
                    setFlagFilter('reject');
                    setSelectedIds(new Set());
                  }}
                  className={`px-2 h-6 text-[11px] font-medium mm-radius transition-colors ${
                    flagFilter === 'reject'
                      ? 'bg-[var(--mm-danger)]/20 text-[var(--mm-danger)]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]'
                  }`}
                >
                  Rejected{rejectedCount > 0 ? ` (${rejectedCount.toLocaleString()})` : ''}
                </button>
              </div>
            )}

            {selection && rejectedCount > 0 && onDeleteAssets && (
              <button
                type="button"
                data-testid="folder-delete-rejected-btn"
                onClick={() => {
                  const folderTitle =
                    breadcrumbs[breadcrumbs.length - 1]?.label ||
                    selectedLibrary?.library_name ||
                    'Folder';
                  onDeleteAssets({
                    kind: 'rejected',
                    libraryId: selection.libraryId,
                    folderPath: selection.folderPath,
                    includeSubfolders,
                    scopeLabel: `Rejected in ${folderTitle}${includeSubfolders ? ' (incl. subfolders)' : ''}`,
                  });
                }}
                title="Delete all rejected photos in this folder from disk (Ctrl+Backspace)"
                className="inline-flex items-center gap-1 px-2.5 h-7 text-[11px] font-semibold border border-[var(--mm-danger)]/70 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/25 mm-radius whitespace-nowrap"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>Delete Rejected ({rejectedCount.toLocaleString()})…</span>
              </button>
            )}

            {onShareAssets && assets.length > 0 && (
              <button
                type="button"
                data-testid="folder-share-btn"
                onClick={() => {
                  const folderTitle =
                    breadcrumbs[breadcrumbs.length - 1]?.label ||
                    selectedLibrary?.library_name ||
                    'Shared Folder';
                  onShareAssets(
                    assets.map((a) => a.id),
                    folderTitle,
                  );
                }}
                className="inline-flex items-center gap-1.5 px-2.5 h-7 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
              >
                <Share2 className="w-3.5 h-3.5" />
                <span>Share Folder</span>
              </button>
            )}

            <label className="inline-flex items-center gap-1.5 px-2 h-7 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 mm-radius cursor-pointer">
              <input
                type="checkbox"
                checked={includeSubfolders}
                onChange={(e) => setIncludeSubfolders(e.target.checked)}
                data-testid="include-subfolders-toggle"
                className="accent-[var(--mm-accent)] w-3.5 h-3.5 cursor-pointer"
              />
              <span>Include subfolders</span>
            </label>

            <select
              aria-label="Sort photos"
              data-testid="folder-sort-select"
              value={sort}
              onChange={(e) => setSort(e.target.value as FolderSort)}
              className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius"
            >
              <option value="newest">Newest</option>
              <option value="oldest">Oldest</option>
              <option value="filename">Filename A–Z</option>
            </select>
          </div>
        </header>

        {/* Move Confirmation + 1-Click Undo Toast */}
        {moveToast && (
          <div
            role="status"
            data-testid="folders-move-toast"
            className={`shrink-0 mx-4 mt-2.5 px-3 py-2 text-xs border flex flex-wrap items-center justify-between gap-2 mm-radius ${
              moveToast.tone === 'error'
                ? 'border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
                : moveToast.tone === 'warning'
                  ? 'border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                  : 'border-emerald-500/45 bg-emerald-500/12 text-emerald-300'
            }`}
          >
            <span>{moveToast.message}</span>
            <div className="flex items-center gap-2 shrink-0">
              {moveToast.undoEntries && moveToast.undoEntries.length > 0 && (
                <button
                  type="button"
                  disabled={movingBusy}
                  data-testid="folders-move-undo-btn"
                  onClick={() => void handleUndoMove(moveToast.undoEntries!)}
                  className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-semibold border border-current bg-black/20 hover:bg-black/35 disabled:opacity-45 mm-radius"
                >
                  <RotateCcw className="w-3 h-3" />
                  <span>Undo</span>
                </button>
              )}
              <button
                type="button"
                aria-label="Dismiss move notification"
                onClick={() => setMoveToast(null)}
                className="opacity-75 hover:opacity-100"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}

        {/* Scrollable Right Pane Body */}
        <div
          style={{ scrollbarGutter: 'stable' }}
          className="flex-1 overflow-y-auto overflow-x-hidden p-4 space-y-5"
        >
          {/* Subfolder Preview Cards */}
          {selectedLibrary && currentSubfolders.length > 0 && (
            <section aria-label="Subfolders" data-testid="subfolder-cards-section" className="space-y-2.5">
              <div className="flex items-center justify-between">
                <h2 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Subfolders ({currentSubfolders.length})
                </h2>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6 gap-2.5">
                {currentSubfolders.map((child) => (
                  <button
                    key={child.path}
                    type="button"
                    onClick={() => navigateToFolder(selectedLibrary.library_id, child.path)}
                    data-testid={`subfolder-card-${child.path}`}
                    className="group text-left overflow-hidden border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/70 bg-[var(--mm-bg-elevated)]/70 mm-radius transition-colors focus:outline-none focus:ring-2 focus:ring-[var(--mm-accent)]"
                  >
                    <div className="aspect-[16/10] w-full bg-[var(--mm-bg)] relative overflow-hidden flex items-center justify-center">
                      {child.cover_asset_id !== null ? (
                        <img
                          src={folderCoverUrl(child.cover_asset_id)}
                          alt={child.name}
                          loading="lazy"
                          decoding="async"
                          className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
                        />
                      ) : (
                        <Folder className="w-8 h-8 text-[var(--mm-fg-muted)]/60" />
                      )}
                    </div>
                    <div className="px-2.5 py-2 flex items-center justify-between gap-2 border-t border-[var(--mm-border)]/60">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <Folder className="w-3.5 h-3.5 shrink-0 text-[var(--mm-accent)]" />
                        <span
                          title={child.name}
                          className="text-xs font-medium text-[var(--mm-fg)] truncate"
                        >
                          {child.name}
                        </span>
                      </div>
                      <span className="shrink-0 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                        {child.total_count.toLocaleString()}
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Photo Grid Section */}
          <section aria-label="Folder photos" className="space-y-2.5">
            {currentSubfolders.length > 0 && (
              <div className="flex items-center justify-between">
                <h2 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Photos ({totalAssets.toLocaleString()})
                </h2>
              </div>
            )}

            {assetsError ? (
              <div className="p-4 border border-[var(--mm-danger)]/40 bg-[var(--mm-bg-elevated)]/60 mm-radius text-xs text-[var(--mm-danger)] flex items-center justify-between gap-3">
                <span>{assetsError}</span>
                <button
                  type="button"
                  onClick={() => {
                    if (selection) {
                      setSelection({ ...selection });
                    }
                  }}
                  className="px-2.5 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius"
                >
                  Retry
                </button>
              </div>
            ) : loadingAssets && assets.length === 0 ? (
              <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-2">
                {Array.from({ length: 12 }).map((_, i) => (
                  <div
                    key={i}
                    className="aspect-square bg-[var(--mm-bg-elevated)] animate-pulse mm-radius border border-[var(--mm-border)]/40"
                  />
                ))}
              </div>
            ) : assets.length === 0 ? (
              <div
                data-testid="folder-empty-photos"
                className="py-10 px-4 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/35 mm-radius text-center space-y-2.5"
              >
                <p className="text-xs font-medium text-[var(--mm-fg)]">
                  {!includeSubfolders && currentSubfolders.length > 0
                    ? 'No direct photos in this folder'
                    : 'No photos in this folder'}
                </p>
                {!includeSubfolders && currentSubfolders.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setIncludeSubfolders(true)}
                    className="px-3 py-1.5 text-xs border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius transition-colors"
                  >
                    Include photos from subfolders
                  </button>
                )}
              </div>
            ) : (
              <>
                <div
                  ref={gridRef}
                  data-testid="folder-photo-grid"
                  className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-2"
                >
                  {assets.map((asset, idx) => {
                    const thumbSrc = asset.grid_url || asset.micro_url || folderCoverUrl(asset.id);
                    const isRejected = asset.flag === 'reject';
                    const isMultiSelected = selectedIds.has(asset.id);
                    const isFocused = focusedIndex === idx;

                    return (
                      <div
                        key={asset.id}
                        role="button"
                        tabIndex={0}
                        draggable={true}
                        data-testid={`folder-asset-tile-${asset.id}`}
                        data-focused={isFocused ? 'true' : 'false'}
                        data-multi-selected={isMultiSelected ? 'true' : 'false'}
                        onDragStart={(e) => {
                          const ids =
                            selectedIds.has(asset.id) && selectedIds.size > 0
                              ? Array.from(selectedIds)
                              : [asset.id];
                          draggedAssetIdsRef.current = ids;
                          setDraggedAssetIds(ids);
                          if (e.dataTransfer) {
                            e.dataTransfer.effectAllowed = 'move';
                            e.dataTransfer.setData(
                              'application/x-mirrormere-assets',
                              JSON.stringify(ids),
                            );
                          }
                        }}
                        onDragEnd={() => {
                          draggedAssetIdsRef.current = [];
                          setDraggedAssetIds([]);
                          setDragOverTarget(null);
                        }}
                        onClick={(e) => {
                          if (e.shiftKey) {
                            e.preventDefault();
                            toggleAssetSelected(idx, true);
                            return;
                          }
                          if (e.ctrlKey || e.metaKey) {
                            e.preventDefault();
                            toggleAssetSelected(idx, false);
                            return;
                          }
                          setFocusedIndex(idx);
                          setLastClickedIndex(idx);
                          handleOpenPhoto(asset, idx);
                        }}
                        style={{ backgroundColor: placeholderBg(asset.blurhash_or_color) }}
                        className={`group relative aspect-square overflow-hidden mm-radius text-left cursor-pointer border focus:outline-none transition-[border-color,opacity] ${
                          isMultiSelected
                            ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] z-10'
                            : isFocused
                              ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/75 z-10'
                              : 'border-[var(--mm-border)]/60 hover:border-[var(--mm-accent)]'
                        } ${isRejected ? 'opacity-45' : 'opacity-100'}`}
                      >
                        <img
                          src={thumbSrc}
                          alt={asset.filename}
                          loading="lazy"
                          decoding="async"
                          className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                        />

                        {/* Top-left selection checkbox + media badges */}
                        <div className="absolute top-1.5 left-1.5 z-20 flex items-center gap-1 pointer-events-none">
                          <button
                            type="button"
                            role="checkbox"
                            aria-checked={isMultiSelected}
                            aria-label={`Select ${asset.filename}`}
                            data-testid={`folder-tile-select-${asset.id}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              toggleAssetSelected(idx, e.shiftKey);
                            }}
                            className={`pointer-events-auto w-5 h-5 rounded flex items-center justify-center border shadow transition-opacity ${
                              isMultiSelected
                                ? 'opacity-100 bg-[var(--mm-accent)] border-[var(--mm-accent)] text-[#11121a]'
                                : selectedIds.size > 0
                                  ? 'opacity-90 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                                  : 'opacity-0 group-hover:opacity-100 focus:opacity-100 bg-black/65 border-white/60 text-transparent hover:border-[var(--mm-accent)]'
                            }`}
                          >
                            <Check className="w-3 h-3 stroke-[3]" />
                          </button>

                          {asset.media_type === 'video' && (
                            <span
                              data-testid={`folder-video-duration-${asset.id}`}
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/75 text-white rounded"
                            >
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
                            <span
                              data-testid={`folder-burst-badge-${asset.id}`}
                              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold bg-black/80 text-white border border-white/20 rounded"
                            >
                              <Layers className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                              <span>{asset.burst_count}</span>
                            </span>
                          )}
                        </div>

                        {/* Top-right Pick / Reject badge + Per-tile Move action */}
                        <div className="absolute top-1.5 right-1.5 z-20 flex items-center gap-1">
                          <button
                            type="button"
                            disabled={movingBusy}
                            data-testid={`folder-tile-move-${asset.id}`}
                            aria-label={`Move ${asset.filename} to folder`}
                            title="Move to Folder…"
                            onClick={(e) => {
                              e.stopPropagation();
                              setMovePickerAssetIds([asset.id]);
                            }}
                            className="opacity-0 group-hover:opacity-100 focus:opacity-100 p-1 rounded bg-black/75 hover:bg-[var(--mm-accent)] text-white hover:text-[#11121a] border border-white/25 transition-opacity"
                          >
                            <FolderInput className="w-3 h-3" />
                          </button>

                          {asset.flag !== 'none' && (
                            <div
                              className="w-5 h-5 rounded-full flex items-center justify-center shadow pointer-events-none"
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
                        </div>

                        {/* Superimposed Star Rating Badge (only shown when rating > 0) */}
                        {asset.rating > 0 && (
                          <StarRatingBadge
                            rating={asset.rating}
                            testId={`folder-tile-stars-${asset.id}`}
                            className="absolute bottom-1.5 right-1.5 z-10"
                          />
                        )}

                        {/* Bottom Metadata Strip (hover / keyboard focus) */}
                        <div
                          className={`pointer-events-none absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent flex items-end justify-between gap-1 transition-opacity ${
                            isFocused ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                          }`}
                        >
                          <span
                            className={`min-w-0 truncate text-[10px] text-white/90 ${
                              asset.rating > 0 ? 'pr-20' : ''
                            }`}
                          >
                            {asset.filename || formatShortDate(asset.captured_at)}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Pagination / Load More */}
                {hasMore && (
                  <div
                    ref={loadMoreSentinelRef}
                    className="pt-3 pb-2 flex items-center justify-center"
                  >
                    <button
                      type="button"
                      disabled={loadingMore}
                      onClick={() => void handleLoadMore()}
                      data-testid="folder-load-more"
                      className="inline-flex items-center gap-2 px-4 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius transition-colors"
                    >
                      {loadingMore && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                      <span>
                        {loadingMore
                          ? 'Loading more…'
                          : `Load More (${Math.max(0, totalAssets - assets.length).toLocaleString()} remaining)`}
                      </span>
                    </button>
                  </div>
                )}
              </>
            )}
          </section>
        </div>

        {/* Floating Bulk Action Bar */}
        {selectedIds.size > 0 && (
          <div
            role="region"
            aria-label="Bulk actions"
            data-testid="bulk-action-bar"
            className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 max-w-[95%] flex flex-wrap items-center gap-2 px-3 py-2 border border-[var(--mm-accent)]/60 bg-[var(--mm-bg-elevated)]/95 backdrop-blur-xs shadow-2xl mm-radius text-xs"
          >
            <span
              data-testid="bulk-selected-count"
              className="font-mono-tabular font-semibold text-[var(--mm-accent)] whitespace-nowrap"
            >
              {selectedIds.size} selected
            </span>

            <button
              type="button"
              data-testid="bulk-select-all"
              onClick={() => setSelectedIds(new Set(assets.map((a) => a.id)))}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              Select All Loaded
            </button>

            <button
              type="button"
              data-testid="bulk-clear-selection"
              onClick={() => {
                setSelectedIds(new Set());
                setLastClickedIndex(null);
                setBulkCollectionOpen(false);
                setBulkFeedback(null);
              }}
              className="px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
            >
              Clear
            </button>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            <div className="flex items-center gap-0.5" role="group" aria-label="Bulk rate">
              {[0, 1, 2, 3, 4, 5].map((r) => (
                <button
                  key={r}
                  type="button"
                  disabled={bulkBusy}
                  data-testid={`bulk-rate-${r}`}
                  aria-label={r === 0 ? 'Clear rating for selected' : `Rate selected ${r} stars`}
                  onClick={() =>
                    void runBulkPatch({ rating: r }, r === 0 ? 'Cleared rating' : `Rated ${r}★`)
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
                disabled={bulkBusy}
                data-testid="bulk-flag-pick"
                onClick={() => void runBulkPatch({ flag: 'pick' }, 'Picked')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-success)]/50 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Check className="w-3 h-3" />
                <span>Pick</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-flag-reject"
                onClick={() => void runBulkPatch({ flag: 'reject' }, 'Rejected')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <X className="w-3 h-3" />
                <span>Reject</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-flag-none"
                onClick={() => void runBulkPatch({ flag: 'none' }, 'Unflagged')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
              >
                <Flag className="w-3 h-3" />
                <span>Unflag</span>
              </button>
            </div>

            <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

            <button
              type="button"
              disabled={bulkBusy || movingBusy || !selectedLibrary}
              data-testid="bulk-move-to-folder-btn"
              onClick={() => setMovePickerAssetIds(Array.from(selectedIds))}
              title="Move selected photos to another folder"
              className="inline-flex items-center gap-1 px-2.5 py-0.5 text-[11px] font-semibold border border-emerald-500/55 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <FolderInput className="w-3 h-3" />
              <span>Move to Folder…</span>
            </button>

            <div className="relative">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-add-collection-btn"
                onClick={() => void handleToggleBulkCollections()}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <FolderPlus className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Add to Collection</span>
              </button>
              {bulkCollectionOpen && (
                <div
                  data-testid="bulk-collection-popover"
                  className="absolute bottom-full right-0 mb-1.5 w-52 max-h-48 overflow-y-auto z-40 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1"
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
                        data-testid={`bulk-collection-option-${col.id}`}
                        onClick={() => void runBulkAddToCollection(col)}
                        className="w-full px-3 py-1.5 text-left text-xs hover:bg-[var(--mm-bg)] truncate"
                      >
                        {col.name}
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>

            {onCompareAssets && selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="folders-compare-btn"
                onClick={() => {
                  const selectedAssets = assets.filter((a) => selectedIds.has(a.id));
                  if (selectedAssets.length >= 2) {
                    onCompareAssets(selectedAssets);
                  }
                }}
                title="Compare selected photos side-by-side"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Columns2 className="w-3 h-3" />
                <span>Compare</span>
              </button>
            )}

            {onOpenCloudApproval && selectedIds.size >= 2 && selectedIds.size <= 12 && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="folders-pick-best-shot-btn"
                onClick={() => {
                  const selectedAssets = assets.filter((a) => selectedIds.has(a.id));
                  if (selectedAssets.length < 2) return;
                  onOpenCloudApproval({
                    operationType: 'cloud_burst_score',
                    assets: selectedAssets,
                    bestShotContext: {
                      source: 'folders',
                      onAssetsPatched: (ids, patch) => {
                        if (!patch.flag) return;
                        const idSet = new Set(ids);
                        setAssets((prev) =>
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
                disabled={bulkBusy}
                data-testid="bulk-geotag-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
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
                disabled={bulkBusy}
                data-testid="bulk-edit-date-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) onEditDate(chosen);
                }}
                title="Edit capture date & EXIF DateTimeOriginal for selected photos"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Edit Date</span>
              </button>
            )}

            {onShareAssets && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-share-btn"
                onClick={() => {
                  const ids = Array.from(selectedIds);
                  const folderLabel = breadcrumbs[breadcrumbs.length - 1]?.label;
                  const title =
                    ids.length === 1
                      ? (assets.find((a) => a.id === ids[0])?.filename ?? 'Shared Photo')
                      : folderLabel
                        ? `${folderLabel} (${ids.length} photos)`
                        : `${ids.length} Selected Photos`;
                  onShareAssets(ids, title);
                }}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Share2 className="w-3 h-3" />
                <span>Share</span>
              </button>
            )}

            {onBatchExportAssets && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-export-library-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) onBatchExportAssets(chosen);
                }}
                title="Export edited JPEGs to another library with optional deferred RAW AI Denoise"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <ImageDown className="w-3 h-3" />
                <span>Export JPEGs</span>
              </button>
            )}

            <button
              type="button"
              disabled={bulkBusy}
              data-testid="bulk-export-xmp-btn"
              onClick={() => void runBulkExportXmp()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Export .xmp</span>
            </button>

            <button
              type="button"
              disabled={bulkBusy}
              data-testid="bulk-retag-btn"
              onClick={() => void runBulkRetag()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
            >
              <RefreshCw className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Re-tag</span>
            </button>

            {onDeleteAssets && (
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="bulk-delete-btn"
                onClick={() => {
                  const chosen = assets.filter((a) => selectedIds.has(a.id));
                  if (chosen.length > 0) {
                    onDeleteAssets({
                      kind: 'selection',
                      assetIds: chosen.map((a) => a.id),
                      loadedAssets: chosen,
                    });
                  }
                }}
                title="Move selected photos to Trash or permanently delete from disk (Ctrl+Backspace)"
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
              >
                <Trash2 className="w-3 h-3" />
                <span>Delete…</span>
              </button>
            )}

            {bulkFeedback && (
              <span
                data-testid="bulk-feedback"
                className="text-[11px] text-[var(--mm-success)] font-medium whitespace-nowrap"
              >
                {bulkFeedback}
              </span>
            )}
          </div>
        )}
      </section>

      {/* Move Photos to Folder Modal */}
      {selectedLibrary && (
        <LibraryFolderPickerModal
          isOpen={movePickerAssetIds !== null && movePickerAssetIds.length > 0}
          libraryId={selectedLibrary.library_id}
          libraryName={selectedLibrary.library_name}
          libraryRootPath={selectedLibrary.root_path}
          libraries={libraries.map((l) => ({
            id: l.library_id,
            name: l.library_name,
            root_path: l.root_path,
          }))}
          currentFolder={selection?.folderPath ?? ''}
          existingFolders={[]}
          title={
            movePickerAssetIds && movePickerAssetIds.length === 1
              ? `Move Photo to Folder`
              : `Move ${movePickerAssetIds?.length ?? 0} Photos to Folder`
          }
          confirmLabel="Move Here"
          onSelect={() => {}}
          onSelectWithLibrary={(targetLibId, folderPath, isNewFolder) => {
            const ids = movePickerAssetIds ?? [];
            setMovePickerAssetIds(null);
            if (ids.length > 0) {
              void executeMoveAssets(ids, targetLibId, folderPath, isNewFolder);
            }
          }}
          onClose={() => setMovePickerAssetIds(null)}
        />
      )}
    </div>
  );
}
