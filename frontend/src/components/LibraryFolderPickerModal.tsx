import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Loader2,
  Search,
  Sparkles,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  foldersApi,
  type FolderMatchReason,
  type FolderNode,
  type FolderSearchHit,
  type LibraryFolderRoot,
} from '../api/folders';

export interface SuggestedFolderOption {
  folder: string;
  is_new_folder: boolean;
  reason?: string;
}

export interface LibraryOption {
  id: number;
  name: string;
  root_path?: string;
}

export interface LibraryFolderPickerModalProps {
  isOpen: boolean;
  libraryId: number;
  libraryName: string;
  libraryRootPath?: string;
  libraries?: LibraryOption[];
  currentFolder: string;
  existingFolders: string[];
  suggestedFolders?: SuggestedFolderOption[];
  title?: string;
  confirmLabel?: string;
  onSelect: (folderPath: string, isNewFolder: boolean) => void;
  onSelectWithLibrary?: (targetLibraryId: number, folderPath: string, isNewFolder: boolean) => void;
  onClose: () => void;
}

function matchReasonBadgeClass(reason: FolderMatchReason): string {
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

interface PickerTreeNode {
  path: string;
  name: string;
  directCount: number;
  totalCount: number;
  isNew: boolean;
  children: PickerTreeNode[];
}

function normalizeRelPath(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '');
}

function normalizeAbsPath(raw: string): string {
  const replaced = raw.trim().replace(/\\/g, '/');
  if (replaced === '/') return '/';
  return replaced.replace(/\/+$/, '');
}

function ancestorPaths(relPath: string): string[] {
  const cleaned = normalizeRelPath(relPath);
  if (!cleaned) return [];
  const parts = cleaned.split('/').filter(Boolean);
  const result: string[] = [];
  let acc = '';
  for (let i = 0; i < parts.length - 1; i += 1) {
    acc = acc ? `${acc}/${parts[i]}` : (parts[i] ?? '');
    if (acc) result.push(acc);
  }
  return result;
}

function validateNewFolderName(raw: string): { valid: boolean; cleaned: string; error: string | null } {
  if (raw.includes('\0')) {
    return { valid: false, cleaned: '', error: 'Folder name cannot contain null characters.' };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { valid: false, cleaned: '', error: null };
  }
  if (trimmed.startsWith('/') || trimmed.startsWith('\\') || trimmed.endsWith('/') || trimmed.endsWith('\\')) {
    return { valid: false, cleaned: '', error: 'Do not include leading or trailing slashes.' };
  }
  if (/^[A-Za-z]:/.test(trimmed)) {
    return { valid: false, cleaned: '', error: 'Enter a folder name, not a drive path.' };
  }
  if (trimmed.includes('\\')) {
    return { valid: false, cleaned: '', error: 'Backslashes are not allowed in folder names.' };
  }
  const segments = trimmed.split('/');
  for (const seg of segments) {
    const segTrimmed = seg.trim();
    if (segTrimmed === '' || segTrimmed === '.' || segTrimmed === '..') {
      return {
        valid: false,
        cleaned: '',
        error: "Parent traversal ('..') and empty path segments are not allowed.",
      };
    }
  }
  return { valid: true, cleaned: segments.map((s) => s.trim()).join('/'), error: null };
}

function sortTreeNodes(nodes: PickerTreeNode[], depth: number): PickerTreeNode[] {
  const sorted = [...nodes].sort((a, b) => {
    if (depth === 0 && /^\d{4}$/.test(a.name) && /^\d{4}$/.test(b.name)) {
      return Number(b.name) - Number(a.name);
    }
    return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
  });
  return sorted.map((node) => ({
    ...node,
    children: sortTreeNodes(node.children, depth + 1),
  }));
}

function buildMergedTree(
  apiRoot: LibraryFolderRoot | null,
  existingFolders: string[],
  extraKnownFolders: Array<{ path: string; isNew: boolean }>,
): { nodes: PickerTreeNode[]; existingSet: Set<string>; rootTotalCount: number } {
  const existingSet = new Set<string>();
  const nodeMap = new Map<string, PickerTreeNode>();

  const ensureNode = (
    relPath: string,
    opts: { directCount?: number; totalCount?: number; isNew: boolean },
  ): PickerTreeNode | null => {
    const cleaned = normalizeRelPath(relPath);
    if (!cleaned) return null;

    const parts = cleaned.split('/').filter(Boolean);
    let currentPath = '';
    let lastNode: PickerTreeNode | null = null;

    for (let i = 0; i < parts.length; i += 1) {
      const segment = parts[i] ?? '';
      currentPath = currentPath ? `${currentPath}/${segment}` : segment;
      const isLeaf = i === parts.length - 1;

      let node = nodeMap.get(currentPath);
      if (!node) {
        node = {
          path: currentPath,
          name: segment,
          directCount: isLeaf ? (opts.directCount ?? 0) : 0,
          totalCount: isLeaf ? (opts.totalCount ?? 0) : 0,
          isNew: opts.isNew && !existingSet.has(currentPath),
          children: [],
        };
        nodeMap.set(currentPath, node);
        if (lastNode) {
          lastNode.children.push(node);
        }
      } else {
        if (!opts.isNew) {
          node.isNew = false;
        }
        if (isLeaf && opts.totalCount !== undefined && opts.totalCount > node.totalCount) {
          node.totalCount = opts.totalCount;
        }
        if (isLeaf && opts.directCount !== undefined && opts.directCount > node.directCount) {
          node.directCount = opts.directCount;
        }
      }

      if (!opts.isNew) {
        existingSet.add(currentPath);
        node.isNew = false;
      }

      lastNode = node;
    }

    return lastNode;
  };

  const ingestApiNodes = (nodes: FolderNode[]) => {
    for (const apiNode of nodes) {
      const cleaned = normalizeRelPath(apiNode.path);
      if (cleaned) {
        ensureNode(cleaned, {
          directCount: apiNode.direct_count,
          totalCount: apiNode.total_count,
          isNew: false,
        });
      }
      if (apiNode.children && apiNode.children.length > 0) {
        ingestApiNodes(apiNode.children);
      }
    }
  };

  if (apiRoot?.children) {
    ingestApiNodes(apiRoot.children);
  }

  for (const folder of existingFolders) {
    const cleaned = normalizeRelPath(folder);
    if (cleaned) {
      ensureNode(cleaned, { isNew: false });
    }
  }

  for (const extra of extraKnownFolders) {
    const cleaned = normalizeRelPath(extra.path);
    if (cleaned) {
      ensureNode(cleaned, { isNew: extra.isNew && !existingSet.has(cleaned) });
    }
  }

  const topLevel = Array.from(nodeMap.values()).filter((node) => !node.path.includes('/'));
  return {
    nodes: sortTreeNodes(topLevel, 0),
    existingSet,
    rootTotalCount: apiRoot?.total_count ?? 0,
  };
}

function filterTreeNodes(
  nodes: PickerTreeNode[],
  lowerQuery: string,
): { nodes: PickerTreeNode[]; autoExpand: Set<string> } {
  const autoExpand = new Set<string>();

  const walk = (list: PickerTreeNode[]): PickerTreeNode[] => {
    const result: PickerTreeNode[] = [];
    for (const node of list) {
      const selfMatches =
        node.name.toLowerCase().includes(lowerQuery) ||
        node.path.toLowerCase().includes(lowerQuery);
      const matchingChildren = walk(node.children);

      if (matchingChildren.length > 0) {
        autoExpand.add(node.path);
        result.push({ ...node, children: matchingChildren });
      } else if (selfMatches) {
        result.push({ ...node, children: node.children });
      }
    }
    return result;
  };

  return { nodes: walk(nodes), autoExpand };
}

function resolveRelativeToRoot(pickedPath: string, rootPath: string): string | null {
  const normRoot = normalizeAbsPath(rootPath);
  const normPicked = normalizeAbsPath(pickedPath);
  if (!normRoot || !normPicked) return null;
  if (normPicked === normRoot) return '';
  if (normRoot === '/') {
    return normPicked.startsWith('/') ? normPicked.slice(1) : null;
  }
  const prefix = `${normRoot}/`;
  if (normPicked.startsWith(prefix)) {
    return normPicked.slice(prefix.length);
  }
  return null;
}

export function LibraryFolderPickerModal({
  isOpen,
  libraryId,
  libraryName,
  libraryRootPath,
  libraries,
  currentFolder,
  existingFolders,
  suggestedFolders,
  title,
  confirmLabel,
  onSelect,
  onSelectWithLibrary,
  onClose,
}: LibraryFolderPickerModalProps) {
  const [activeLibraryId, setActiveLibraryId] = useState<number>(libraryId);
  const [allApiRoots, setAllApiRoots] = useState<LibraryFolderRoot[]>([]);
  const [apiRoot, setApiRoot] = useState<LibraryFolderRoot | null>(null);
  const [loadingTree, setLoadingTree] = useState(false);
  const [treeError, setTreeError] = useState<string | null>(null);

  const [filterQuery, setFilterQuery] = useState('');
  const [searchHits, setSearchHits] = useState<FolderSearchHit[]>([]);
  const [searchingFolders, setSearchingFolders] = useState(false);
  const [selectedPath, setSelectedPath] = useState<string>('');
  const [expandedPaths, setExpandedPaths] = useState<Set<string>>(() => new Set());
  const [extraDiskFolders, setExtraDiskFolders] = useState<string[]>([]);

  // Inline "+ New Folder" state
  const [creatingNewFolder, setCreatingNewFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState('');

  // Secondary "Browse on Disk..." state
  const [browsingDisk, setBrowsingDisk] = useState(false);
  const [diskError, setDiskError] = useState<string | null>(null);

  const newFolderInputRef = useRef<HTMLInputElement | null>(null);
  const filterInputRef = useRef<HTMLInputElement | null>(null);

  const activeLibraryMeta = useMemo(() => {
    const fromProp = libraries?.find((l) => l.id === activeLibraryId);
    const fromApi = allApiRoots.find((l) => l.library_id === activeLibraryId);
    return {
      id: activeLibraryId,
      name: fromProp?.name ?? fromApi?.library_name ?? libraryName,
      rootPath:
        fromProp?.root_path ??
        fromApi?.root_path ??
        (activeLibraryId === libraryId ? libraryRootPath : undefined) ??
        '',
    };
  }, [activeLibraryId, allApiRoots, libraries, libraryId, libraryName, libraryRootPath]);

  const emitSelect = useCallback(
    (folderPath: string, isNewFolder: boolean, overrideLibraryId?: number) => {
      const targetLibId = overrideLibraryId ?? activeLibraryId;
      onSelectWithLibrary?.(targetLibId, folderPath, isNewFolder);
      onSelect(folderPath, isNewFolder);
    },
    [activeLibraryId, onSelect, onSelectWithLibrary],
  );

  const normalizedCurrent = useMemo(() => normalizeRelPath(currentFolder), [currentFolder]);

  const dedupedSuggestions = useMemo<SuggestedFolderOption[]>(() => {
    if (!suggestedFolders || suggestedFolders.length === 0) return [];
    const seen = new Set<string>();
    const out: SuggestedFolderOption[] = [];
    for (const item of suggestedFolders) {
      const cleaned = normalizeRelPath(item.folder);
      if (seen.has(cleaned)) continue;
      seen.add(cleaned);
      out.push({
        folder: cleaned,
        is_new_folder: item.is_new_folder,
        reason: item.reason,
      });
    }
    return out;
  }, [suggestedFolders]);

  // Reset modal state and fetch live folder tree whenever opened
  useEffect(() => {
    if (!isOpen) return;

    const initialTarget = normalizeRelPath(currentFolder);
    setActiveLibraryId(libraryId);
    setSelectedPath(initialTarget);
    setFilterQuery('');
    setSearchHits([]);
    setSearchingFolders(false);
    setCreatingNewFolder(false);
    setNewFolderName('');
    setDiskError(null);
    setTreeError(null);
    setExtraDiskFolders([]);
    setExpandedPaths(new Set(ancestorPaths(initialTarget)));

    const controller = new AbortController();
    setLoadingTree(true);

    void foldersApi
      .getFolderTree(controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const libs = res.libraries ?? [];
        setAllApiRoots(libs);
        const matched = libs.find((lib) => lib.library_id === libraryId) ?? null;
        setApiRoot(matched);
        if (matched && matched.children.length <= 6) {
          setExpandedPaths((prev) => {
            const next = new Set(prev);
            for (const child of matched.children) {
              const cleaned = normalizeRelPath(child.path);
              if (cleaned) next.add(cleaned);
            }
            return next;
          });
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setApiRoot(null);
        setTreeError(
          err instanceof Error
            ? `Could not load full folder tree (${err.message}). Showing known folders.`
            : 'Could not load full folder tree. Showing known folders.',
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoadingTree(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [isOpen, libraryId, currentFolder]);

  // Keep apiRoot synced when user switches target library inside modal
  useEffect(() => {
    if (!isOpen || allApiRoots.length === 0) return;
    const matched = allApiRoots.find((lib) => lib.library_id === activeLibraryId) ?? null;
    setApiRoot(matched);
    if (matched && matched.children.length <= 6) {
      setExpandedPaths((prev) => {
        const next = new Set(prev);
        for (const child of matched.children) {
          const cleaned = normalizeRelPath(child.path);
          if (cleaned) next.add(cleaned);
        }
        return next;
      });
    }
  }, [isOpen, activeLibraryId, allApiRoots]);

  // Debounced multi-token + semantic folder search via foldersApi.searchFolders
  useEffect(() => {
    if (!isOpen) return;
    const q = filterQuery.trim();
    if (q.length < 2) {
      setSearchHits([]);
      setSearchingFolders(false);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setSearchingFolders(true);
      void foldersApi
        .searchFolders(q, {
          libraryId: activeLibraryId,
          limit: 20,
          signal: controller.signal,
        })
        .then((res) => {
          if (controller.signal.aborted) return;
          setSearchHits(res.items ?? []);
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            setSearchHits([]);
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
  }, [isOpen, filterQuery, activeLibraryId]);

  // Focus the inline new folder input whenever opened
  useEffect(() => {
    if (creatingNewFolder && newFolderInputRef.current) {
      newFolderInputRef.current.focus();
    }
  }, [creatingNewFolder]);

  // Close on Escape (or cancel inline new-folder creator first)
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        if (creatingNewFolder) {
          setCreatingNewFolder(false);
          setNewFolderName('');
        } else {
          onClose();
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [isOpen, creatingNewFolder, onClose]);

  const { nodes: mergedNodes, existingSet, rootTotalCount } = useMemo(() => {
    const extras: Array<{ path: string; isNew: boolean }> = [];
    for (const diskPath of extraDiskFolders) {
      extras.push({ path: diskPath, isNew: false });
    }
    if (normalizedCurrent) {
      extras.push({ path: normalizedCurrent, isNew: true });
    }
    return buildMergedTree(apiRoot, existingFolders, extras);
  }, [apiRoot, existingFolders, extraDiskFolders, normalizedCurrent]);

  // Auto-expand top-level branches when there are only a few folders in existingFolders
  useEffect(() => {
    if (!isOpen) return;
    if (mergedNodes.length > 0 && mergedNodes.length <= 6) {
      setExpandedPaths((prev) => {
        let changed = false;
        const next = new Set(prev);
        for (const node of mergedNodes) {
          if (!next.has(node.path)) {
            next.add(node.path);
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    }
  }, [isOpen, mergedNodes]);

  const trimmedFilter = filterQuery.trim();
  const { nodes: visibleNodes, autoExpand } = useMemo(() => {
    if (!trimmedFilter) {
      return { nodes: mergedNodes, autoExpand: new Set<string>() };
    }
    return filterTreeNodes(mergedNodes, trimmedFilter.toLowerCase());
  }, [mergedNodes, trimmedFilter]);

  const effectiveRootPath = activeLibraryMeta.rootPath;

  const newFolderValidation = useMemo(
    () => validateNewFolderName(newFolderName),
    [newFolderName],
  );

  const pendingNewFullPath = useMemo(() => {
    if (!creatingNewFolder || !newFolderValidation.valid || !newFolderValidation.cleaned) {
      return null;
    }
    return selectedPath
      ? `${selectedPath}/${newFolderValidation.cleaned}`
      : newFolderValidation.cleaned;
  }, [creatingNewFolder, newFolderValidation, selectedPath]);

  const selectedIsNew = useMemo(() => {
    if (pendingNewFullPath !== null) {
      return !existingSet.has(pendingNewFullPath);
    }
    if (!selectedPath) return false;
    return !existingSet.has(selectedPath);
  }, [existingSet, pendingNewFullPath, selectedPath]);

  const previewPath = pendingNewFullPath ?? selectedPath;

  const toggleExpand = useCallback((path: string) => {
    setExpandedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  }, []);

  const handleConfirmNewFolder = useCallback(() => {
    if (!newFolderValidation.valid || !newFolderValidation.cleaned) return;
    const nextPath = selectedPath
      ? `${selectedPath}/${newFolderValidation.cleaned}`
      : newFolderValidation.cleaned;
    const isNew = !existingSet.has(nextPath);
    emitSelect(nextPath, isNew);
  }, [emitSelect, existingSet, newFolderValidation, selectedPath]);

  const handleConfirmSelection = useCallback(() => {
    if (creatingNewFolder && newFolderName.trim().length > 0) {
      handleConfirmNewFolder();
      return;
    }
    emitSelect(selectedPath, selectedPath !== '' && !existingSet.has(selectedPath));
  }, [
    creatingNewFolder,
    emitSelect,
    existingSet,
    handleConfirmNewFolder,
    newFolderName,
    selectedPath,
  ]);

  const handleBrowseOnDisk = useCallback(async () => {
    setBrowsingDisk(true);
    setDiskError(null);
    try {
      const res = await apiClient.pickDirectory({
        title: title ?? `Browse inside ${libraryName}`,
        initial_path: effectiveRootPath || undefined,
      });
      if (res.status === 'cancelled') {
        return;
      }
      if (res.status === 'unavailable') {
        setDiskError(
          res.message ||
            'Native disk browser is unavailable in this environment. Browse the library tree below instead.',
        );
        return;
      }
      if (res.status === 'selected' && res.path) {
        if (!effectiveRootPath) {
          setDiskError(
            `Cannot validate disk path because "${libraryName}" root path is unknown.`,
          );
          return;
        }
        const rel = resolveRelativeToRoot(res.path, effectiveRootPath);
        if (rel === null) {
          setDiskError(
            `Selected folder "${res.path}" is outside "${libraryName}" (${effectiveRootPath}). Please choose a folder inside your main library.`,
          );
          return;
        }
        if (rel) {
          setExtraDiskFolders((prev) => (prev.includes(rel) ? prev : [...prev, rel]));
          setExpandedPaths((prev) => {
            const next = new Set(prev);
            for (const anc of ancestorPaths(rel)) next.add(anc);
            return next;
          });
        }
        setSelectedPath(rel);
        setCreatingNewFolder(false);
        setNewFolderName('');
      }
    } catch (err) {
      setDiskError(
        `Could not open disk browser: ${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setBrowsingDisk(false);
    }
  }, [effectiveRootPath, libraryName, title]);

  if (!isOpen) return null;

  const modalTitle = title ?? `Choose Folder in ${activeLibraryMeta.name}`;
  const parentDisplayLabel = selectedPath || `${activeLibraryMeta.name} (Library Root)`;

  const renderNewFolderCreator = (depth: number) => (
    <div
      data-testid="library-picker-new-folder-panel"
      style={{ marginLeft: `${Math.min(depth, 6) * 16 + 12}px` }}
      className="my-1.5 mr-2 p-2.5 border border-emerald-500/45 bg-emerald-500/8 mm-radius space-y-2"
    >
      <div className="flex items-center justify-between gap-2 text-[11px]">
        <span className="text-[var(--mm-fg-muted)] truncate">
          New folder inside{' '}
          <strong className="text-[var(--mm-fg)] font-mono-tabular">
            {parentDisplayLabel}
          </strong>
        </span>
        <button
          type="button"
          onClick={() => {
            setCreatingNewFolder(false);
            setNewFolderName('');
          }}
          aria-label="Cancel new folder"
          className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>

      <div className="flex items-center gap-1.5">
        <input
          ref={newFolderInputRef}
          type="text"
          spellCheck={false}
          value={newFolderName}
          onChange={(e) => setNewFolderName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              e.stopPropagation();
              handleConfirmNewFolder();
            }
          }}
          placeholder={`New folder name inside "${parentDisplayLabel}"`}
          aria-label={`New folder name inside ${parentDisplayLabel}`}
          data-testid="library-picker-new-folder-input"
          className="min-w-0 flex-1 h-7 px-2.5 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-emerald-400 focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
        />
        <button
          type="button"
          data-testid="library-picker-new-folder-confirm"
          disabled={!newFolderValidation.valid || !newFolderValidation.cleaned}
          onClick={handleConfirmNewFolder}
          className="inline-flex items-center gap-1 h-7 px-2.5 text-xs font-semibold bg-emerald-500 text-[#0d1410] hover:bg-emerald-400 disabled:opacity-40 transition-colors shrink-0 mm-radius"
        >
          <Check className="w-3.5 h-3.5" />
          <span>Use New Folder</span>
        </button>
      </div>

      {newFolderValidation.error && (
        <div
          data-testid="library-picker-new-folder-error"
          className="flex items-center gap-1.5 text-[11px] text-[var(--mm-danger)]"
        >
          <AlertCircle className="w-3.5 h-3.5 shrink-0" />
          <span>{newFolderValidation.error}</span>
        </div>
      )}

      {pendingNewFullPath && (
        <div
          data-testid="library-picker-new-folder-preview"
          className="flex flex-wrap items-center gap-1.5 text-[11px]"
        >
          <span className="text-[var(--mm-fg-muted)]">Destination:</span>
          <code className="px-1.5 py-0.5 bg-[var(--mm-bg)] border border-emerald-500/40 text-[var(--mm-fg)] font-mono-tabular mm-radius break-all">
            {pendingNewFullPath}
          </code>
          <span className="px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius">
            NEW
          </span>
        </div>
      )}
    </div>
  );

  // Track whether the selected parent was rendered inside the visible tree
  const isPathVisibleInNodes = (nodes: PickerTreeNode[], target: string): boolean => {
    for (const node of nodes) {
      if (node.path === target) return true;
      if (isPathVisibleInNodes(node.children, target)) return true;
    }
    return false;
  };
  const selectedParentVisible =
    selectedPath === '' || isPathVisibleInNodes(visibleNodes, selectedPath);

  const renderTreeNodes = (nodes: PickerTreeNode[], depth: number) =>
    nodes.map((node) => {
      const hasChildren = node.children.length > 0;
      const isExpanded = trimmedFilter
        ? autoExpand.has(node.path) || expandedPaths.has(node.path)
        : expandedPaths.has(node.path);
      const isSelected = selectedPath === node.path;

      return (
        <div key={node.path}>
          <div
            data-testid={`library-picker-node-${node.path}`}
            data-selected={isSelected ? 'true' : 'false'}
            style={{ paddingLeft: `${depth * 18 + 8}px` }}
            onClick={() => {
              setSelectedPath(node.path);
              setDiskError(null);
            }}
            onDoubleClick={() => {
              emitSelect(node.path, node.isNew);
            }}
            className={`group flex items-center justify-between gap-2 pr-2.5 py-1.5 cursor-pointer select-none border transition-colors mm-radius ${
              isSelected
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/14 text-[var(--mm-fg)]'
                : 'border-transparent hover:bg-[var(--mm-bg)]/80 text-[var(--mm-fg)]'
            }`}
          >
            <div className="flex items-center gap-1.5 min-w-0 flex-1">
              {hasChildren ? (
                <button
                  type="button"
                  data-testid={`library-picker-toggle-${node.path}`}
                  aria-label={isExpanded ? `Collapse ${node.name}` : `Expand ${node.name}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleExpand(node.path);
                  }}
                  className="inline-flex items-center justify-center w-4 h-4 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] shrink-0"
                >
                  {isExpanded ? (
                    <ChevronDown className="w-3.5 h-3.5" />
                  ) : (
                    <ChevronRight className="w-3.5 h-3.5" />
                  )}
                </button>
              ) : (
                <span className="w-4 h-4 shrink-0" />
              )}

              {isExpanded || isSelected ? (
                <FolderOpen
                  className={`w-3.5 h-3.5 shrink-0 ${
                    node.isNew ? 'text-emerald-400' : 'text-[var(--mm-accent)]'
                  }`}
                />
              ) : (
                <Folder
                  className={`w-3.5 h-3.5 shrink-0 ${
                    node.isNew ? 'text-emerald-400' : 'text-[var(--mm-fg-muted)]'
                  }`}
                />
              )}

              <span className="truncate text-xs font-medium" title={node.path}>
                {node.name}
              </span>

              {node.isNew && (
                <span className="px-1.5 py-0.2 text-[9px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius shrink-0">
                  NEW
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                title={`Create subfolder inside ${node.path}`}
                aria-label={`New subfolder inside ${node.name}`}
                onClick={(e) => {
                  e.stopPropagation();
                  setSelectedPath(node.path);
                  setExpandedPaths((prev) => new Set(prev).add(node.path));
                  setCreatingNewFolder(true);
                  setNewFolderName('');
                }}
                className="opacity-0 group-hover:opacity-100 focus:opacity-100 p-0.5 text-[var(--mm-fg-muted)] hover:text-emerald-300 transition-opacity"
              >
                <FolderPlus className="w-3.5 h-3.5" />
              </button>
              {node.totalCount > 0 && (
                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] bg-[var(--mm-bg)] border border-[var(--mm-border)]/70 mm-radius">
                  {node.totalCount}
                </span>
              )}
            </div>
          </div>

          {creatingNewFolder && isSelected && renderNewFolderCreator(depth + 1)}

          {hasChildren && isExpanded && (
            <div>{renderTreeNodes(node.children, depth + 1)}</div>
          )}
        </div>
      );
    });

  return (
    <div
      className="fixed inset-0 z-[65] flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label={modalTitle}
      data-testid="library-folder-picker-modal"
      onClick={(e) => {
        e.stopPropagation();
        onClose();
      }}
    >
      <div
        className="w-full max-w-2xl h-[min(620px,86vh)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden text-xs text-[var(--mm-fg)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-7 h-7 rounded-md border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-center text-[var(--mm-accent)] shrink-0">
              <FolderOpen className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-[var(--mm-fg)] truncate">
                {modalTitle}
              </h2>
              <p
                className="text-[11px] text-[var(--mm-fg-muted)] truncate font-mono-tabular"
                title={effectiveRootPath || activeLibraryMeta.name}
              >
                {activeLibraryMeta.name}
                {effectiveRootPath ? ` · ${effectiveRootPath}` : ''}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {libraries && libraries.length > 1 && (
              <select
                aria-label="Target library"
                data-testid="library-picker-library-select"
                value={activeLibraryId}
                onChange={(e) => {
                  setActiveLibraryId(Number(e.target.value));
                  setSelectedPath('');
                  setDiskError(null);
                }}
                className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              >
                {libraries.map((lib) => (
                  <option key={lib.id} value={lib.id}>
                    {lib.name}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              data-testid="library-picker-browse-disk-btn"
              disabled={browsingDisk}
              onClick={() => void handleBrowseOnDisk()}
              className="inline-flex items-center gap-1.5 h-7 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 disabled:opacity-50 transition-colors mm-radius"
            >
              {browsingDisk ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <HardDrive className="w-3.5 h-3.5" />
              )}
              <span>Browse on Disk…</span>
            </button>

            <button
              type="button"
              onClick={onClose}
              aria-label="Close Library Folder Picker"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Quick Filter + New Folder Action Bar */}
        <div className="shrink-0 px-4 py-2.5 border-b border-[var(--mm-border)]/80 bg-[var(--mm-bg)]/55 flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              ref={filterInputRef}
              type="text"
              spellCheck={false}
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
              placeholder="Search folders (fuzzy & semantic, e.g. evie's birthday)…"
              aria-label="Filter folders"
              data-testid="library-picker-filter-input"
              className="w-full h-7 pl-8 pr-7 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
            />
            {filterQuery && (
              <button
                type="button"
                aria-label="Clear filter"
                onClick={() => setFilterQuery('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          <button
            type="button"
            data-testid="library-picker-new-folder-btn"
            onClick={() => {
              setCreatingNewFolder(true);
              setNewFolderName('');
              if (selectedPath) {
                setExpandedPaths((prev) => new Set(prev).add(selectedPath));
              }
            }}
            className="inline-flex items-center gap-1.5 h-7 px-2.5 text-xs font-medium border border-emerald-500/45 bg-emerald-500/12 text-emerald-300 hover:bg-emerald-500/22 transition-colors shrink-0 mm-radius"
          >
            <FolderPlus className="w-3.5 h-3.5" />
            <span>+ New Folder</span>
          </button>
        </div>

        {/* Suggested Folders Strip */}
        {dedupedSuggestions.length > 0 && (
          <div
            data-testid="library-picker-suggestions"
            className="shrink-0 px-4 py-2 border-b border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/35 flex flex-wrap items-center gap-1.5"
          >
            <span className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--mm-fg-muted)] mr-1">
              <Sparkles className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>Suggested:</span>
            </span>
            {dedupedSuggestions.map((item) => (
              <button
                key={item.folder || '__root__'}
                type="button"
                data-testid={`library-picker-suggestion-${item.folder || 'root'}`}
                title={item.reason || `Select ${item.folder || activeLibraryMeta.name}`}
                onClick={() => emitSelect(item.folder, item.is_new_folder)}
                className="inline-flex items-center gap-1.5 px-2 py-1 text-[11px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] transition-colors mm-radius"
              >
                <span>{item.folder || `${activeLibraryMeta.name} (Root)`}</span>
                {item.is_new_folder && (
                  <span className="px-1 py-0.2 text-[9px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 rounded">
                    NEW
                  </span>
                )}
              </button>
            ))}
          </div>
        )}

        {/* Inline Warnings / Errors */}
        {(diskError || treeError) && (
          <div className="shrink-0 px-4 pt-2 space-y-1.5">
            {diskError && (
              <div
                data-testid="library-picker-disk-error"
                className="flex items-start gap-2 px-3 py-2 text-xs border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
              >
                <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{diskError}</span>
              </div>
            )}
            {treeError && (
              <div className="flex items-center gap-2 px-3 py-1.5 text-[11px] border border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius">
                <AlertCircle className="w-3.5 h-3.5 shrink-0" />
                <span>{treeError}</span>
              </div>
            )}
          </div>
        )}

        {/* Smart / Semantic Folder Search Hits */}
        {trimmedFilter.length >= 2 && (searchingFolders || searchHits.length > 0) && (
          <div
            data-testid="library-picker-search-results"
            className="shrink-0 px-3 py-2 border-b border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/45 max-h-48 overflow-y-auto space-y-1"
          >
            <div className="flex items-center justify-between px-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              <span className="inline-flex items-center gap-1">
                <Sparkles className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Matching Folders ({searchHits.length})</span>
              </span>
              {searchingFolders && <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />}
            </div>
            {searchHits.map((hit) => {
              const hitPath = normalizeRelPath(hit.folder_path);
              const isSelected = selectedPath === hitPath && activeLibraryId === hit.library_id;
              const coverSrc =
                hit.cover_url ||
                (hit.cover_asset_id !== null ? foldersApi.folderCoverUrl(hit.cover_asset_id) : null);
              return (
                <div
                  key={`${hit.library_id}:${hitPath}`}
                  role="button"
                  tabIndex={0}
                  data-testid={`library-picker-search-hit-${hitPath || 'root'}`}
                  onClick={() => {
                    if (hit.library_id !== activeLibraryId) {
                      setActiveLibraryId(hit.library_id);
                    }
                    setSelectedPath(hitPath);
                    setExpandedPaths((prev) => {
                      const next = new Set(prev);
                      for (const anc of ancestorPaths(hitPath)) next.add(anc);
                      return next;
                    });
                    setDiskError(null);
                  }}
                  onDoubleClick={() => emitSelect(hitPath, false, hit.library_id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      emitSelect(hitPath, false, hit.library_id);
                    }
                  }}
                  className={`flex items-center justify-between gap-2 px-2 py-1.5 cursor-pointer border transition-colors mm-radius ${
                    isSelected
                      ? 'border-[var(--mm-accent)]/70 bg-[var(--mm-accent)]/15'
                      : 'border-transparent hover:border-[var(--mm-border)] hover:bg-[var(--mm-bg)]/80'
                  }`}
                >
                  <div className="flex items-center gap-2 min-w-0 flex-1">
                    {coverSrc ? (
                      <img
                        src={coverSrc}
                        alt=""
                        className="w-7 h-7 rounded object-cover shrink-0 border border-[var(--mm-border)]/70"
                      />
                    ) : (
                      <div className="w-7 h-7 rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/70 flex items-center justify-center shrink-0">
                        <Folder className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                        {hit.leaf_name || hit.library_name}
                      </div>
                      <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] truncate">
                        {hitPath || `${hit.library_name} (Root)`}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <span
                      data-testid={`library-picker-match-badge-${hit.match_reason}`}
                      className={`px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide border mm-radius ${matchReasonBadgeClass(hit.match_reason)}`}
                    >
                      {hit.match_reason}
                    </span>
                    <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] bg-[var(--mm-bg)] border border-[var(--mm-border)]/70 mm-radius">
                      {hit.asset_count}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Browsable Nested Folder Tree */}
        <div
          data-testid="library-picker-tree"
          className="flex-1 overflow-y-auto px-3 py-2.5 space-y-0.5"
        >
          {/* Library Root Row */}
          <div
            data-testid="library-picker-tree-root"
            data-selected={selectedPath === '' ? 'true' : 'false'}
            onClick={() => {
              setSelectedPath('');
              setDiskError(null);
            }}
            onDoubleClick={() => {
              emitSelect('', false);
            }}
            className={`group flex items-center justify-between gap-2 px-2.5 py-1.5 cursor-pointer select-none border transition-colors mm-radius ${
              selectedPath === ''
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/14 text-[var(--mm-fg)]'
                : 'border-transparent hover:bg-[var(--mm-bg)]/80 text-[var(--mm-fg)]'
            }`}
          >
            <div className="flex items-center gap-2 min-w-0">
              <HardDrive className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
              <span className="font-semibold truncate">{activeLibraryMeta.name}</span>
              <span className="text-[10px] text-[var(--mm-fg-muted)] uppercase tracking-wide">
                Root
              </span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              {loadingTree && (
                <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
              )}
              {rootTotalCount > 0 && (
                <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] bg-[var(--mm-bg)] border border-[var(--mm-border)]/70 mm-radius">
                  {rootTotalCount}
                </span>
              )}
            </div>
          </div>

          {creatingNewFolder && (selectedPath === '' || !selectedParentVisible) &&
            renderNewFolderCreator(1)}

          {visibleNodes.length > 0 ? (
            <div className="pt-0.5 space-y-0.5">{renderTreeNodes(visibleNodes, 1)}</div>
          ) : loadingTree ? (
            <div className="py-8 flex items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
              <Loader2 className="w-4 h-4 animate-spin text-[var(--mm-accent)]" />
              <span>Loading library folders…</span>
            </div>
          ) : trimmedFilter && searchHits.length === 0 && !searchingFolders ? (
            <div
              data-testid="library-picker-empty-filter"
              className="py-8 text-center space-y-2 text-xs text-[var(--mm-fg-muted)]"
            >
              <p>No folders match “{trimmedFilter}”.</p>
              <button
                type="button"
                onClick={() => setFilterQuery('')}
                className="px-2.5 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
              >
                Clear Filter
              </button>
            </div>
          ) : trimmedFilter ? null : (
            <div className="py-6 text-center text-xs text-[var(--mm-fg-muted)]">
              No subfolders yet — click <strong>+ New Folder</strong> to create one.
            </div>
          )}
        </div>

        {/* Footer: Live Preview + Cancel + Use This Folder */}
        <div className="shrink-0 px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex flex-wrap items-center justify-between gap-3">
          <div
            data-testid="library-picker-footer-preview"
            className="min-w-0 flex-1 flex items-center gap-1.5 text-xs"
          >
            <Folder className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
            <span
              className="truncate font-mono-tabular text-[var(--mm-fg)]"
              title={
                previewPath
                  ? `${activeLibraryMeta.name} / ${previewPath}`
                  : `${activeLibraryMeta.name} / (Root)`
              }
            >
              <span className="text-[var(--mm-fg-muted)]">{activeLibraryMeta.name} / </span>
              <span>{previewPath || '(Library Root)'}</span>
            </span>
            {selectedIsNew && (
              <span
                data-testid="library-picker-footer-new-badge"
                className="px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius shrink-0"
              >
                NEW
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              data-testid="library-picker-cancel-btn"
              onClick={onClose}
              className="h-8 px-3 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60 transition-colors mm-radius"
            >
              Cancel
            </button>
            <button
              type="button"
              data-testid="library-picker-confirm-btn"
              disabled={creatingNewFolder && newFolderName.trim().length > 0 && !newFolderValidation.valid}
              onClick={handleConfirmSelection}
              className="inline-flex items-center gap-1.5 h-8 px-3.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-45 transition-opacity mm-radius"
            >
              <Check className="w-3.5 h-3.5" />
              <span>{confirmLabel ?? 'Use This Folder'}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
