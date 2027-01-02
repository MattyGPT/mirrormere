import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowUp,
  ChevronRight,
  ExternalLink,
  Eye,
  EyeOff,
  Folder,
  FolderLock,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Home,
  Image,
  RefreshCw,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { BrowseDirectoryResponse, FsDirectoryEntry, FsQuickLink } from '../api/types';

export interface FolderPickerModalProps {
  open: boolean;
  title?: string;
  initialPath?: string;
  selectLabel?: string;
  onSelect: (path: string, suggestedName?: string | null) => void;
  onClose: () => void;
}

interface BreadcrumbSegment {
  label: string;
  path: string;
}

export function deriveFolderName(path: string): string | null {
  const trimmed = path.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return null;
  const parts = trimmed.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? null;
}

function buildBreadcrumbs(currentPath: string): BreadcrumbSegment[] {
  if (!currentPath) return [];

  const windowsDriveMatch = /^([A-Za-z]:)[\\/]*(.*)$/.exec(currentPath);
  if (windowsDriveMatch) {
    const drive = windowsDriveMatch[1] ?? '';
    const rest = windowsDriveMatch[2] ?? '';
    const parts = rest.split(/[\\/]+/).filter(Boolean);
    const segments: BreadcrumbSegment[] = [{ label: `${drive}\\`, path: `${drive}\\` }];
    let acc = `${drive}\\`;
    for (const part of parts) {
      acc = acc.endsWith('\\') ? `${acc}${part}` : `${acc}\\${part}`;
      segments.push({ label: part, path: acc });
    }
    return segments;
  }

  const normalized = currentPath.replace(/\/+$/, '') || '/';
  if (normalized === '/') {
    return [{ label: '/', path: '/' }];
  }
  const parts = normalized.split('/').filter(Boolean);
  const segments: BreadcrumbSegment[] = [{ label: '/', path: '/' }];
  let acc = '';
  for (const part of parts) {
    acc += `/${part}`;
    segments.push({ label: part, path: acc });
  }
  return segments;
}

function quickLinkIcon(link: FsQuickLink) {
  const lower = link.label.toLowerCase();
  if (lower.includes('home')) return Home;
  if (lower.includes('photo') || lower.includes('picture') || lower.includes('image')) return Image;
  if (
    lower.includes('drive') ||
    lower.includes('mount') ||
    lower.includes('media') ||
    lower.includes('volume') ||
    lower.includes('root') ||
    link.path === '/'
  ) {
    return HardDrive;
  }
  return Folder;
}

export const FolderPickerModal = memo(function FolderPickerModal({
  open,
  title = 'Choose Folder',
  initialPath,
  selectLabel = 'Select Folder',
  onSelect,
  onClose,
}: FolderPickerModalProps) {
  const [browseData, setBrowseData] = useState<BrowseDirectoryResponse | null>(null);
  const [showHidden, setShowHidden] = useState(false);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [focusedIndex, setFocusedIndex] = useState(-1);
  const [loading, setLoading] = useState(false);
  const [launchingNative, setLaunchingNative] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [creatingFolder, setCreatingFolder] = useState(false);
  const [newFolderName, setNewFolderName] = useState('');
  const [creatingFolderBusy, setCreatingFolderBusy] = useState(false);

  const requestSeqRef = useRef(0);
  const listContainerRef = useRef<HTMLDivElement | null>(null);
  const newFolderInputRef = useRef<HTMLInputElement | null>(null);

  const dirEntries = useMemo<FsDirectoryEntry[]>(
    () => (browseData?.entries ?? []).filter((entry) => entry.is_dir),
    [browseData],
  );

  const breadcrumbs = useMemo(
    () => buildBreadcrumbs(browseData?.current_path ?? ''),
    [browseData?.current_path],
  );

  const effectivePath = selectedPath ?? browseData?.current_path ?? '';

  const loadDirectory = useCallback(
    async (targetPath: string | undefined, hidden: boolean, allowFallbackToHome = false) => {
      const seq = ++requestSeqRef.current;
      setLoading(true);
      setError(null);
      try {
        const res = await apiClient.browseDirectory(targetPath, hidden);
        if (seq !== requestSeqRef.current) return;
        setBrowseData(res);
        setSelectedPath(null);
        setFocusedIndex(-1);
      } catch (err) {
        if (seq !== requestSeqRef.current) return;
        if (allowFallbackToHome && targetPath) {
          try {
            const fallback = await apiClient.browseDirectory(undefined, hidden);
            if (seq !== requestSeqRef.current) return;
            setBrowseData(fallback);
            setSelectedPath(null);
            setFocusedIndex(-1);
            return;
          } catch (fallbackErr) {
            if (seq !== requestSeqRef.current) return;
            setError(`Could not open directory: ${String(fallbackErr)}`);
            return;
          }
        }
        setError(`Could not open directory: ${String(err)}`);
      } finally {
        if (seq === requestSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [],
  );

  // Load initial directory whenever the modal opens
  useEffect(() => {
    if (!open) return;
    setSelectedPath(null);
    setFocusedIndex(-1);
    setError(null);
    setCreatingFolder(false);
    setNewFolderName('');
    void loadDirectory(initialPath?.trim() || undefined, showHidden, Boolean(initialPath?.trim()));
    // Only run on open / initialPath change; showHidden toggle triggers its own load
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialPath, loadDirectory]);

  // Auto-focus inline new folder input when toggled open
  useEffect(() => {
    if (creatingFolder) {
      newFolderInputRef.current?.focus();
    }
  }, [creatingFolder]);

  // Keep focused entry scrolled into view
  useEffect(() => {
    if (focusedIndex < 0 || !listContainerRef.current) return;
    const row = listContainerRef.current.querySelector<HTMLElement>(
      `[data-entry-index="${focusedIndex}"]`,
    );
    if (row && typeof row.scrollIntoView === 'function') {
      row.scrollIntoView({ block: 'nearest' });
    }
  }, [focusedIndex]);

  // Keyboard navigation while modal is open
  useEffect(() => {
    if (!open) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        if (creatingFolder) {
          setCreatingFolder(false);
          setNewFolderName('');
          return;
        }
        onClose();
        return;
      }

      const active = document.activeElement;
      const isToolbarControl =
        active instanceof HTMLElement && active.closest('[data-picker-control="true"]') !== null;
      if (isToolbarControl && active instanceof HTMLInputElement) {
        return;
      }

      if (e.key === 'ArrowDown') {
        if (dirEntries.length === 0) return;
        e.preventDefault();
        e.stopPropagation();
        const nextIdx =
          focusedIndex < 0 ? 0 : Math.min(focusedIndex + 1, dirEntries.length - 1);
        const nextEntry = dirEntries[nextIdx];
        if (!nextEntry) return;
        setFocusedIndex(nextIdx);
        setSelectedPath(nextEntry.path);
        return;
      }

      if (e.key === 'ArrowUp') {
        if (dirEntries.length === 0) return;
        e.preventDefault();
        e.stopPropagation();
        const nextIdx = focusedIndex <= 0 ? 0 : focusedIndex - 1;
        const nextEntry = dirEntries[nextIdx];
        if (!nextEntry) return;
        setFocusedIndex(nextIdx);
        setSelectedPath(nextEntry.path);
        return;
      }

      if (e.key === 'Enter' && !isToolbarControl) {
        if (focusedIndex >= 0 && focusedIndex < dirEntries.length) {
          const entry = dirEntries[focusedIndex];
          if (entry && entry.readable) {
            e.preventDefault();
            e.stopPropagation();
            void loadDirectory(entry.path, showHidden);
          }
        }
        return;
      }

      if (e.key === 'Backspace' && !isToolbarControl) {
        if (browseData?.parent_path) {
          e.preventDefault();
          e.stopPropagation();
          void loadDirectory(browseData.parent_path, showHidden);
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true);
    };
  }, [
    open,
    creatingFolder,
    dirEntries,
    focusedIndex,
    browseData?.parent_path,
    showHidden,
    loadDirectory,
    onClose,
  ]);

  if (!open) return null;

  const handleToggleHidden = () => {
    const next = !showHidden;
    setShowHidden(next);
    void loadDirectory(browseData?.current_path || initialPath || undefined, next);
  };

  const handleOpenNativePicker = async () => {
    setLaunchingNative(true);
    setError(null);
    try {
      const res = await apiClient.pickDirectory({
        title,
        initial_path: browseData?.current_path || initialPath || undefined,
      });
      if (res.status === 'selected' && res.path) {
        onSelect(res.path, res.suggested_name ?? deriveFolderName(res.path));
      } else if (res.status === 'unavailable') {
        setError(res.message || 'Native file manager is unavailable in this environment.');
      }
    } catch (err) {
      setError(`Could not open native file manager: ${String(err)}`);
    } finally {
      setLaunchingNative(false);
    }
  };

  const handleConfirmSelect = () => {
    if (!effectivePath) return;
    onSelect(effectivePath, deriveFolderName(effectivePath));
  };

  const handleCreateFolder = async () => {
    const parent = browseData?.current_path;
    const trimmed = newFolderName.trim();
    if (!parent || !trimmed || creatingFolderBusy) return;
    setCreatingFolderBusy(true);
    setError(null);
    try {
      const created = await apiClient.createDirectory(parent, trimmed);
      const nextHidden = showHidden || created.name.startsWith('.');
      if (nextHidden !== showHidden) {
        setShowHidden(nextHidden);
      }
      const refreshed = await apiClient.browseDirectory(parent, nextHidden);
      setBrowseData(refreshed);
      const dirs = (refreshed.entries ?? []).filter((e) => e.is_dir);
      const idx = dirs.findIndex((e) => e.path === created.path);
      setSelectedPath(created.path);
      setFocusedIndex(idx);
      setCreatingFolder(false);
      setNewFolderName('');
    } catch (err) {
      setError(`Could not create folder: ${String(err)}`);
    } finally {
      setCreatingFolderBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-black/75 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      data-testid="folder-picker-modal"
      onClick={(e) => {
        e.stopPropagation();
        onClose();
      }}
    >
      <div
        className="w-full max-w-3xl h-[min(580px,85vh)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden isolate [contain:layout_paint] text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <FolderOpen className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
            <h2 className="text-sm font-semibold text-[var(--mm-fg)] truncate">{title}</h2>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {browseData?.native_picker_available && (
              <button
                type="button"
                data-picker-control="true"
                data-testid="folder-picker-native-btn"
                disabled={launchingNative}
                onClick={() => void handleOpenNativePicker()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 disabled:opacity-50 mm-radius font-medium"
              >
                <ExternalLink className="w-3.5 h-3.5" />
                <span>{launchingNative ? 'Opening…' : 'Open Native File Manager'}</span>
              </button>
            )}
            <button
              type="button"
              data-picker-control="true"
              onClick={onClose}
              aria-label="Close Folder Picker"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Toolbar: Up button + Breadcrumbs + Show hidden toggle */}
        <div className="shrink-0 px-3 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/50 flex items-center gap-2">
          <button
            type="button"
            data-picker-control="true"
            disabled={!browseData?.parent_path || loading}
            onClick={() => {
              if (browseData?.parent_path) {
                void loadDirectory(browseData.parent_path, showHidden);
              }
            }}
            aria-label="Up one level"
            title="Up one level (Backspace)"
            className="inline-flex items-center justify-center w-7 h-7 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] disabled:opacity-40 mm-radius shrink-0"
          >
            <ArrowUp className="w-3.5 h-3.5" />
          </button>

          <nav
            aria-label="Current directory breadcrumbs"
            data-testid="folder-picker-breadcrumbs"
            className="flex-1 min-w-0 flex items-center gap-0.5 overflow-x-auto px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius font-mono-tabular text-[11px]"
          >
            {breadcrumbs.length === 0 ? (
              <span className="text-[var(--mm-fg-muted)]">…</span>
            ) : (
              breadcrumbs.map((seg, idx) => {
                const isLast = idx === breadcrumbs.length - 1;
                return (
                  <span key={seg.path} className="inline-flex items-center shrink-0">
                    {idx > 0 && (
                      <ChevronRight className="w-3 h-3 text-[var(--mm-fg-muted)] mx-0.5 shrink-0" />
                    )}
                    <button
                      type="button"
                      data-picker-control="true"
                      onClick={() => void loadDirectory(seg.path, showHidden)}
                      className={`px-1 py-0.5 rounded transition-colors ${
                        isLast
                          ? 'text-[var(--mm-fg)] font-semibold'
                          : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] hover:bg-[var(--mm-bg-elevated)]'
                      }`}
                    >
                      {seg.label}
                    </button>
                  </span>
                );
              })
            )}
          </nav>

          <button
            type="button"
            data-picker-control="true"
            data-testid="folder-picker-new-folder-btn"
            disabled={!browseData?.current_path || loading}
            onClick={() => {
              setError(null);
              setCreatingFolder((prev) => !prev);
            }}
            title="Create a new folder inside the current directory"
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 border mm-radius shrink-0 transition-colors disabled:opacity-40 ${
              creatingFolder
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
            }`}
          >
            <FolderPlus className="w-3.5 h-3.5" />
            <span>New Folder</span>
          </button>

          <button
            type="button"
            data-picker-control="true"
            role="switch"
            aria-checked={showHidden}
            aria-label="Show hidden folders"
            onClick={handleToggleHidden}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 border mm-radius shrink-0 transition-colors ${
              showHidden
                ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            {showHidden ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            <span>Show hidden</span>
          </button>
        </div>

        {/* Inline New Folder Bar */}
        {creatingFolder && (
          <form
            data-testid="folder-picker-new-folder-form"
            onSubmit={(e) => {
              e.preventDefault();
              void handleCreateFolder();
            }}
            className="shrink-0 px-3 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-accent)]/8 flex items-center gap-2"
          >
            <FolderPlus className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
            <input
              ref={newFolderInputRef}
              type="text"
              data-picker-control="true"
              data-testid="folder-picker-new-folder-input"
              value={newFolderName}
              onChange={(e) => setNewFolderName(e.target.value)}
              placeholder="New folder name (e.g. RAW Imports)…"
              disabled={creatingFolderBusy}
              className="flex-1 min-w-0 px-2.5 py-1 border border-[var(--mm-accent)]/50 bg-[var(--mm-bg)] text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius focus:outline-none focus:border-[var(--mm-accent)]"
            />
            <button
              type="submit"
              data-picker-control="true"
              data-testid="folder-picker-new-folder-submit"
              disabled={!newFolderName.trim() || creatingFolderBusy}
              className="px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius shrink-0"
            >
              {creatingFolderBusy ? 'Creating…' : 'Create'}
            </button>
            <button
              type="button"
              data-picker-control="true"
              disabled={creatingFolderBusy}
              onClick={() => {
                setCreatingFolder(false);
                setNewFolderName('');
              }}
              className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius shrink-0"
            >
              Cancel
            </button>
          </form>
        )}

        {/* Error Banner */}
        {error && (
          <div className="shrink-0 px-4 py-2 border-b border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] flex items-center justify-between gap-2">
            <span className="truncate">{error}</span>
            <button
              type="button"
              data-picker-control="true"
              onClick={() =>
                void loadDirectory(browseData?.current_path || initialPath || undefined, showHidden)
              }
              className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-danger)]/50 rounded hover:bg-[var(--mm-danger)]/15 shrink-0"
            >
              <RefreshCw className="w-3 h-3" />
              <span>Retry</span>
            </button>
          </div>
        )}

        {/* Body: Quick Places sidebar + Folder list */}
        <div className="flex-1 flex min-h-0">
          {/* Quick Places Sidebar */}
          <aside
            aria-label="Quick Places"
            data-testid="folder-picker-quick-links"
            className="w-48 shrink-0 border-r border-[var(--mm-border)] bg-[var(--mm-bg)]/55 p-2 space-y-1 overflow-y-auto overscroll-contain [contain:layout_paint]"
          >
            <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Quick Places
            </div>
            {(browseData?.quick_links ?? []).length === 0 ? (
              <div className="px-2 py-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                {loading ? 'Loading…' : 'No quick places'}
              </div>
            ) : (
              (browseData?.quick_links ?? []).map((link) => {
                const Icon = quickLinkIcon(link);
                const active = browseData?.current_path === link.path;
                return (
                  <button
                    key={`${link.label}:${link.path}`}
                    type="button"
                    data-picker-control="true"
                    onClick={() => void loadDirectory(link.path, showHidden)}
                    title={link.path}
                    className={`w-full flex items-center gap-2 px-2.5 py-1.5 mm-radius text-left transition-colors ${
                      active
                        ? 'bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40 font-medium'
                        : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)]/60 border border-transparent'
                    }`}
                  >
                    <Icon className="w-3.5 h-3.5 shrink-0" />
                    <span className="truncate">{link.label}</span>
                  </button>
                );
              })
            )}
          </aside>

          {/* Main Folder List */}
          <div
            ref={listContainerRef}
            role="listbox"
            aria-label="Subfolders"
            data-testid="folder-picker-entries"
            className="flex-1 min-w-0 overflow-y-auto overscroll-contain [contain:layout_paint] p-2 space-y-0.5"
          >
            {loading && !browseData ? (
              <div className="py-12 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
                Loading folders…
              </div>
            ) : dirEntries.length === 0 ? (
              <div className="py-12 px-4 text-center space-y-1.5 text-[var(--mm-fg-muted)]">
                <Folder className="w-7 h-7 mx-auto opacity-40" />
                <div className="text-[var(--mm-fg)] font-medium">No subfolders here</div>
                <div className="text-[11px]">
                  Click <span className="text-[var(--mm-accent)] font-medium">{selectLabel}</span>{' '}
                  below to choose this folder.
                </div>
              </div>
            ) : (
              dirEntries.map((entry, idx) => {
                const isSelected = selectedPath === entry.path;
                const isFocused = focusedIndex === idx;
                return (
                  <div
                    key={entry.path}
                    role="option"
                    aria-selected={isSelected}
                    aria-disabled={!entry.readable}
                    data-entry-index={idx}
                    data-testid="folder-picker-entry"
                    onClick={() => {
                      setFocusedIndex(idx);
                      setSelectedPath(entry.path);
                    }}
                    onDoubleClick={() => {
                      if (entry.readable) {
                        void loadDirectory(entry.path, showHidden);
                      }
                    }}
                    className={`flex items-center justify-between gap-2 px-2.5 py-2 mm-radius border select-none transition-colors ${
                      !entry.readable
                        ? 'opacity-45 cursor-not-allowed border-transparent text-[var(--mm-fg-muted)]'
                        : isSelected || isFocused
                          ? 'cursor-pointer border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                          : 'cursor-pointer border-transparent hover:bg-[var(--mm-bg)]/70 text-[var(--mm-fg)]'
                    }`}
                  >
                    <div className="flex items-center gap-2 min-w-0 flex-1">
                      {entry.readable ? (
                        <Folder
                          className={`w-4 h-4 shrink-0 ${
                            isSelected ? 'text-[var(--mm-accent)]' : 'text-[var(--mm-fg-muted)]'
                          }`}
                        />
                      ) : (
                        <FolderLock className="w-4 h-4 shrink-0 text-[var(--mm-fg-muted)]" />
                      )}
                      <span className="truncate font-medium">{entry.name}</span>
                      {!entry.readable && (
                        <span className="text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                          (unreadable)
                        </span>
                      )}
                    </div>
                    {entry.readable && entry.has_children && (
                      <button
                        type="button"
                        data-picker-control="true"
                        aria-label={`Open ${entry.name}`}
                        title={`Open ${entry.name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void loadDirectory(entry.path, showHidden);
                        }}
                        className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] rounded shrink-0"
                      >
                        <ChevronRight className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="shrink-0 px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Selected Folder
            </div>
            <div
              data-testid="folder-picker-selected-path"
              title={effectivePath}
              className="font-mono-tabular text-[11px] text-[var(--mm-fg)] truncate"
            >
              {effectivePath || '—'}
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              data-picker-control="true"
              onClick={onClose}
              className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
            >
              Cancel
            </button>
            <button
              type="button"
              data-picker-control="true"
              data-testid="folder-picker-select-btn"
              disabled={!effectivePath || loading}
              onClick={handleConfirmSelect}
              className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
            >
              {selectLabel}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
