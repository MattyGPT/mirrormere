import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Film,
  Folder,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Layers,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  Search,
  Star,
  X,
} from 'lucide-react';
import {
  folderCoverUrl,
  type FolderNode,
  type FolderSort,
  getFolderAssets,
  getFolderTree,
  type LibraryFolderRoot,
} from '../api/folders';
import type { AssetSummary } from '../api/types';

export interface FoldersViewProps {
  onOpenAsset?: (asset: AssetSummary, loadedAssets: AssetSummary[]) => void;
  onOpenLoupeWithAssets?: (assets: AssetSummary[], index: number) => void;
  onOpenSettings?: (tab?: number) => void;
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
const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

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
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return `${MONTH_NAMES[d.getUTCMonth()] ?? ''} ${d.getUTCDate()}, ${d.getUTCFullYear()}`;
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

export function FoldersView({
  onOpenAsset,
  onOpenLoupeWithAssets,
  onOpenSettings,
}: FoldersViewProps) {
  const [libraries, setLibraries] = useState<LibraryFolderRoot[]>([]);
  const [loadingTree, setLoadingTree] = useState(true);
  const [treeError, setTreeError] = useState<string | null>(null);

  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [treeFilter, setTreeFilter] = useState('');
  const [expandedKeys, setExpandedKeys] = useState<Set<string>>(() => new Set());
  const [selection, setSelection] = useState<FolderSelection | null>(null);

  const [includeSubfolders, setIncludeSubfolders] = useState(true);
  const [sort, setSort] = useState<FolderSort>('newest');

  const [assets, setAssets] = useState<AssetSummary[]>([]);
  const [totalAssets, setTotalAssets] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [loadingAssets, setLoadingAssets] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [assetsError, setAssetsError] = useState<string | null>(null);

  const loadMoreSentinelRef = useRef<HTMLDivElement | null>(null);
  const assetReqIdRef = useRef(0);

  const loadTree = useCallback(async () => {
    setLoadingTree(true);
    setTreeError(null);
    try {
      const res = await getFolderTree();
      const libs = res.libraries ?? [];
      setLibraries(libs);

      setExpandedKeys((prev) => {
        const next = new Set(prev);
        for (const lib of libs) {
          next.add(nodeKey(lib.library_id, ''));
        }
        return next;
      });

      setSelection((prev) => {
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
  }, [loadTree]);

  // Fetch first page whenever selection, includeSubfolders, or sort changes
  useEffect(() => {
    if (!selection) {
      setAssets([]);
      setTotalAssets(0);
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
        limit: PAGE_LIMIT,
        offset: 0,
      },
      controller.signal,
    )
      .then((res) => {
        if (reqId !== assetReqIdRef.current) return;
        setAssets(res.items ?? []);
        setTotalAssets(res.total ?? 0);
        setHasMore(Boolean(res.has_more));
        setNextOffset(res.next_offset ?? null);
      })
      .catch((err) => {
        if (isAbortError(err) || reqId !== assetReqIdRef.current) return;
        setAssets([]);
        setTotalAssets(0);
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
  }, [selection, includeSubfolders, sort]);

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
  }, [selection, hasMore, nextOffset, loadingMore, loadingAssets, includeSubfolders, sort]);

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
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      for (const anc of ancestorPaths(folderPath)) {
        next.add(nodeKey(libraryId, anc));
      }
      return next;
    });
  }, []);

  const handleOpenPhoto = useCallback(
    (asset: AssetSummary, index: number) => {
      onOpenAsset?.(asset, assets);
      onOpenLoupeWithAssets?.(assets, index);
    },
    [assets, onOpenAsset, onOpenLoupeWithAssets],
  );

  const isExpanded = (key: string): boolean =>
    expandedKeys.has(key) || autoExpandedKeys.has(key);

  const renderFolderTreeNode = (libraryId: number, node: FolderNode, depth: number) => {
    const key = nodeKey(libraryId, node.path);
    const hasChildren = node.children.length > 0;
    const expanded = isExpanded(key);
    const active =
      selection?.libraryId === libraryId && selection?.folderPath === node.path;

    return (
      <div key={key} role="treeitem" aria-expanded={hasChildren ? expanded : undefined}>
        <div
          style={{ paddingLeft: `${depth * 14 + 6}px` }}
          className={`group flex items-center gap-1 pr-2 py-1 text-xs mm-radius border transition-colors ${
            active
              ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
              : 'border-transparent text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
          }`}
        >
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
            ) : filteredLibraries.length === 0 ? (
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

                return (
                  <div
                    key={rootKey}
                    role="treeitem"
                    aria-expanded={hasChildren ? expanded : undefined}
                  >
                    <div
                      className={`group flex items-center gap-1 px-1.5 py-1.5 text-xs font-medium mm-radius border transition-colors ${
                        active
                          ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                          : 'border-transparent text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
                      }`}
                    >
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
      <section className="flex-1 min-w-0 h-full flex flex-col overflow-hidden">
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

          <div className="flex items-center gap-2.5 shrink-0">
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
                  data-testid="folder-photo-grid"
                  className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-2"
                >
                  {assets.map((asset, idx) => {
                    const thumbSrc = asset.grid_url || asset.micro_url || folderCoverUrl(asset.id);
                    const isRejected = asset.flag === 'reject';

                    return (
                      <button
                        key={asset.id}
                        type="button"
                        data-testid={`folder-asset-tile-${asset.id}`}
                        onClick={() => handleOpenPhoto(asset, idx)}
                        style={{ backgroundColor: placeholderBg(asset.blurhash_or_color) }}
                        className={`group relative aspect-square overflow-hidden mm-radius text-left cursor-pointer border border-[var(--mm-border)]/60 hover:border-[var(--mm-accent)] focus:outline-none focus:ring-2 focus:ring-[var(--mm-accent)] transition-[border-color,opacity] ${
                          isRejected ? 'opacity-45' : 'opacity-100'
                        }`}
                      >
                        <img
                          src={thumbSrc}
                          alt={asset.filename}
                          loading="lazy"
                          decoding="async"
                          className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                        />

                        {/* Top-left media badges */}
                        <div className="absolute top-1.5 left-1.5 flex items-center gap-1 pointer-events-none">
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

                        {/* Bottom Metadata / Rating Strip */}
                        <div
                          className={`absolute inset-x-0 bottom-0 px-2 py-1.5 bg-gradient-to-t from-black/80 via-black/40 to-transparent flex items-end justify-between gap-1 transition-opacity ${
                            asset.rating > 0
                              ? 'opacity-100'
                              : 'opacity-0 group-hover:opacity-100'
                          }`}
                        >
                          <span className="min-w-0 truncate text-[10px] text-white/90">
                            {asset.filename || formatShortDate(asset.captured_at)}
                          </span>
                          {asset.rating > 0 && (
                            <span
                              className="flex items-center gap-0.5 shrink-0"
                              aria-label={`Rated ${asset.rating} stars`}
                            >
                              {Array.from({ length: asset.rating }).map((_, s) => (
                                <Star
                                  key={s}
                                  className="w-2.5 h-2.5 fill-[var(--mm-warning)] text-[var(--mm-warning)]"
                                />
                              ))}
                            </span>
                          )}
                        </div>
                      </button>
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
      </section>
    </div>
  );
}
