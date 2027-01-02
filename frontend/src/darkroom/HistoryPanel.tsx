import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Check,
  Clock,
  FileCheck2,
  FileCode2,
  History,
  ImageDown,
  Loader2,
  Redo2,
  RotateCcw,
  Save,
  Undo2,
} from 'lucide-react';
import type { EditStackOut, ParametricRecipe } from '../api/types';
import { cloneRecipe, describeRecipeChange, normalizeRecipe } from './recipeUtils';

export interface EditHistoryEntry {
  id: string;
  key: string;
  label: string;
  timestamp: number;
  recipe: ParametricRecipe;
}

export type AutoSaveState = 'idle' | 'saving' | 'saved' | 'error';

export interface UseEditHistoryResult {
  entries: EditHistoryEntry[];
  cursor: number;
  canUndo: boolean;
  canRedo: boolean;
  pushSnapshot: (next: ParametricRecipe, explicitLabel?: string) => void;
  undo: () => ParametricRecipe | null;
  redo: () => ParametricRecipe | null;
  jumpTo: (index: number) => ParametricRecipe | null;
  reset: (baseRecipe: ParametricRecipe, label?: string) => void;
}

const MAX_HISTORY_ENTRIES = 80;
const COALESCE_WINDOW_MS = 450;

export function useEditHistory(initialRecipe: ParametricRecipe): UseEditHistoryResult {
  const [state, setState] = useState<{ entries: EditHistoryEntry[]; cursor: number }>(() => ({
    entries: [
      {
        id: 'init-0',
        key: 'init',
        label: 'Initial State',
        timestamp: Date.now(),
        recipe: cloneRecipe(normalizeRecipe(initialRecipe)),
      },
    ],
    cursor: 0,
  }));

  const stateRef = useRef(state);
  stateRef.current = state;

  const pushSnapshot = useCallback((nextRaw: ParametricRecipe, explicitLabel?: string) => {
    const next = cloneRecipe(normalizeRecipe(nextRaw));
    const now = Date.now();
    setState((prev) => {
      const current = prev.entries[prev.cursor];
      if (current && JSON.stringify(current.recipe) === JSON.stringify(next)) {
        return prev;
      }
      const diff = current
        ? describeRecipeChange(current.recipe, next)
        : { key: 'edit', label: 'Adjustment' };
      const label = explicitLabel?.trim() || diff.label;
      const key = explicitLabel ? `explicit:${explicitLabel}` : diff.key;

      // Coalesce rapid slider drags on the same control within COALESCE_WINDOW_MS
      if (
        !explicitLabel &&
        prev.cursor > 0 &&
        current &&
        current.key === key &&
        now - current.timestamp <= COALESCE_WINDOW_MS
      ) {
        const updated = prev.entries.slice(0, prev.cursor + 1);
        updated[prev.cursor] = {
          ...current,
          label,
          timestamp: now,
          recipe: next,
        };
        return { entries: updated, cursor: prev.cursor };
      }

      const trimmed = prev.entries.slice(0, prev.cursor + 1);
      trimmed.push({
        id: `h-${now}-${trimmed.length}`,
        key,
        label,
        timestamp: now,
        recipe: next,
      });

      const bounded =
        trimmed.length > MAX_HISTORY_ENTRIES
          ? trimmed.slice(trimmed.length - MAX_HISTORY_ENTRIES)
          : trimmed;

      return {
        entries: bounded,
        cursor: bounded.length - 1,
      };
    });
  }, []);

  const undo = useCallback((): ParametricRecipe | null => {
    const cur = stateRef.current;
    if (cur.cursor <= 0) return null;
    const nextCursor = cur.cursor - 1;
    const target = cur.entries[nextCursor];
    if (!target) return null;
    setState({ entries: cur.entries, cursor: nextCursor });
    return cloneRecipe(target.recipe);
  }, []);

  const redo = useCallback((): ParametricRecipe | null => {
    const cur = stateRef.current;
    if (cur.cursor >= cur.entries.length - 1) return null;
    const nextCursor = cur.cursor + 1;
    const target = cur.entries[nextCursor];
    if (!target) return null;
    setState({ entries: cur.entries, cursor: nextCursor });
    return cloneRecipe(target.recipe);
  }, []);

  const jumpTo = useCallback((index: number): ParametricRecipe | null => {
    const cur = stateRef.current;
    if (index < 0 || index >= cur.entries.length) return null;
    const target = cur.entries[index];
    if (!target) return null;
    setState({ entries: cur.entries, cursor: index });
    return cloneRecipe(target.recipe);
  }, []);

  const reset = useCallback((baseRecipe: ParametricRecipe, label = 'Initial State') => {
    const entry: EditHistoryEntry = {
      id: `init-${Date.now()}`,
      key: 'init',
      label,
      timestamp: Date.now(),
      recipe: cloneRecipe(normalizeRecipe(baseRecipe)),
    };
    setState({ entries: [entry], cursor: 0 });
  }, []);

  return {
    entries: state.entries,
    cursor: state.cursor,
    canUndo: state.cursor > 0,
    canRedo: state.cursor < state.entries.length - 1,
    pushSnapshot,
    undo,
    redo,
    jumpTo,
    reset,
  };
}

export interface HistoryPanelProps {
  entries: EditHistoryEntry[];
  cursor: number;
  canUndo: boolean;
  canRedo: boolean;
  autoSaveState: AutoSaveState;
  savingEdit: boolean;
  stackHistory: EditStackOut[];
  onUndo: () => void;
  onRedo: () => void;
  onJumpTo: (index: number) => void;
  onApplyStackVersion: (stack: EditStackOut) => void;
  onSaveEdit: () => void;
  onRevertEdit: () => void;
  onOpenSaveVersion: () => void;
  filename?: string;
  canCommitToFile?: boolean;
  hasParametricChanges?: boolean;
  hasOriginalBackup?: boolean;
  committingToFile?: boolean;
  restoringOriginal?: boolean;
  onCommitToFile?: (keepBackup: boolean) => void;
  onRestoreOriginal?: () => void;
  onOpenXmpExport: () => void;
}

export function HistoryPanel({
  entries,
  cursor,
  canUndo,
  canRedo,
  autoSaveState,
  savingEdit,
  stackHistory,
  onUndo,
  onRedo,
  onJumpTo,
  onApplyStackVersion,
  onSaveEdit,
  onRevertEdit,
  onOpenSaveVersion,
  filename = 'this file',
  canCommitToFile = false,
  hasParametricChanges = false,
  hasOriginalBackup = false,
  committingToFile = false,
  restoringOriginal = false,
  onCommitToFile,
  onRestoreOriginal,
  onOpenXmpExport,
}: HistoryPanelProps) {
  const [commitConfirmOpen, setCommitConfirmOpen] = useState(false);
  const [commitKeepBackup, setCommitKeepBackup] = useState(true);
  const [restoreConfirmOpen, setRestoreConfirmOpen] = useState(false);
  // Subtle time ticker only needed if formatting relative times; show HH:MM:SS cleanly
  const formatTime = (ts: number) => {
    try {
      return new Date(ts).toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });
    } catch {
      return '';
    }
  };

  useEffect(() => {
    // No-op hook slot for future scroll-to-active-step behavior
  }, [cursor]);

  return (
    <div data-testid="loupe-history-panel" className="space-y-4 text-xs">
      {/* Header + Auto-Save Status Pill */}
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <History className="w-4 h-4 text-[var(--mm-accent)]" />
          <h3 className="text-sm font-semibold">Edit History</h3>
        </div>
        <span
          data-testid="history-autosave-pill"
          className={`inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium rounded-full border ${
            autoSaveState === 'saving'
              ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
              : autoSaveState === 'saved'
                ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                : autoSaveState === 'error'
                  ? 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
          }`}
        >
          {autoSaveState === 'saving' ? (
            <>
              <Loader2 className="w-2.5 h-2.5 animate-spin" />
              <span>Saving…</span>
            </>
          ) : autoSaveState === 'saved' ? (
            <>
              <Check className="w-2.5 h-2.5" />
              <span>Saved</span>
            </>
          ) : autoSaveState === 'error' ? (
            <span>Save failed</span>
          ) : (
            <span>Auto-save on</span>
          )}
        </span>
      </div>

      {/* Undo / Redo Action Bar */}
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          data-testid="history-undo-btn"
          disabled={!canUndo}
          onClick={onUndo}
          title="Undo (Ctrl+Z)"
          className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-40 mm-radius"
        >
          <Undo2 className="w-3.5 h-3.5" />
          <span>Undo</span>
        </button>
        <button
          type="button"
          data-testid="history-redo-btn"
          disabled={!canRedo}
          onClick={onRedo}
          title="Redo (Ctrl+Shift+Z)"
          className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-40 mm-radius"
        >
          <Redo2 className="w-3.5 h-3.5" />
          <span>Redo</span>
        </button>
      </div>

      {/* Session Step List (newest on top, click any step to jump) */}
      <section className="space-y-1.5">
        <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] font-semibold">
          <span>Session Steps ({entries.length})</span>
          <span className="font-mono-tabular">
            {cursor + 1}/{entries.length}
          </span>
        </div>

        <div
          data-testid="history-steps-list"
          className="max-h-72 overflow-y-auto space-y-1 pr-0.5"
        >
          {[...entries]
            .map((entry, idx) => ({ entry, idx }))
            .reverse()
            .map(({ entry, idx }) => {
              const isCurrent = idx === cursor;
              const isFuture = idx > cursor;
              return (
                <button
                  key={entry.id}
                  type="button"
                  data-testid={`history-step-${idx}`}
                  aria-current={isCurrent ? 'step' : undefined}
                  onClick={() => onJumpTo(idx)}
                  className={`w-full text-left px-2.5 py-1.5 border mm-radius transition-colors flex items-center justify-between gap-2 ${
                    isCurrent
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)] font-medium'
                      : isFuture
                        ? 'border-[var(--mm-border)]/50 bg-[var(--mm-bg)]/40 text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
                        : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                  }`}
                >
                  <span className="truncate">{entry.label}</span>
                  <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] shrink-0">
                    {formatTime(entry.timestamp)}
                  </span>
                </button>
              );
            })}
        </div>
      </section>

      {/* Explicit Commit / Revert / Export Workflow Controls */}
      <section className="space-y-2 pt-3 border-t border-[var(--mm-border)]">
        <div className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] font-semibold">
          Non-Destructive Stack Actions
        </div>
        <button
          type="button"
          disabled={savingEdit}
          onClick={onOpenSaveVersion}
          className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 px-3 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
        >
          <ImageDown className="w-3.5 h-3.5" />
          <span>Save New Version…</span>
        </button>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={savingEdit}
            onClick={onSaveEdit}
            className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 mm-radius"
          >
            <Save className="w-3.5 h-3.5" />
            <span>Save Edit</span>
          </button>
          <button
            type="button"
            disabled={savingEdit}
            onClick={onRevertEdit}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] disabled:opacity-50 mm-radius"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Revert</span>
          </button>
          <button
            type="button"
            onClick={onOpenXmpExport}
            className="inline-flex items-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            title="Export .xmp sidecar"
          >
            <FileCode2 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>XMP</span>
          </button>
        </div>

        {onCommitToFile && (
          <button
            type="button"
            data-testid="history-commit-to-file-btn"
            disabled={
              savingEdit ||
              committingToFile ||
              restoringOriginal ||
              !canCommitToFile ||
              !hasParametricChanges
            }
            onClick={() => {
              setRestoreConfirmOpen(false);
              setCommitConfirmOpen((v) => !v);
            }}
            title={
              !canCommitToFile
                ? 'Only JPEG, PNG, and WebP files can be overwritten in-place (RAW/HEIC originals are protected)'
                : !hasParametricChanges
                  ? 'Make an edit first to commit directly onto the file on disk'
                  : `Bake edits directly into ${filename} on disk & reset sliders to 0`
            }
            className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 px-3 font-medium border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/20 disabled:opacity-40 mm-radius"
          >
            {committingToFile ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <FileCheck2 className="w-3.5 h-3.5" />
            )}
            <span>{committingToFile ? 'Committing to File…' : 'Commit Edits to File'}</span>
          </button>
        )}

        {commitConfirmOpen && onCommitToFile && (
          <div
            data-testid="history-commit-confirm"
            className="p-2.5 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/10 mm-radius space-y-2 text-[11px]"
          >
            <div className="text-[var(--mm-fg)] leading-snug">
              Overwrite <code className="font-mono-tabular font-semibold">{filename}</code> on disk
              and reset sliders to 0?
            </div>
            <label className="flex items-start gap-1.5 text-[10px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={commitKeepBackup}
                onChange={(e) => setCommitKeepBackup(e.target.checked)}
                className="accent-[var(--mm-accent)] mt-0.5"
              />
              <span>Keep hidden safety backup (enables Restore Original)</span>
            </label>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-testid="history-confirm-commit-btn"
                disabled={committingToFile}
                onClick={() => {
                  setCommitConfirmOpen(false);
                  onCommitToFile(commitKeepBackup);
                }}
                className="flex-1 py-1.5 px-2 font-semibold bg-[var(--mm-warning)] text-[#11121a] hover:opacity-90 mm-radius"
              >
                Confirm Commit
              </button>
              <button
                type="button"
                onClick={() => setCommitConfirmOpen(false)}
                className="px-2.5 py-1.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-radius"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {hasOriginalBackup && onRestoreOriginal && (
          <div className="flex items-center justify-between gap-2 p-2 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/80 mm-radius text-[10px]">
            <span className="text-[var(--mm-fg-muted)]">Original backup available</span>
            {!restoreConfirmOpen ? (
              <button
                type="button"
                data-testid="history-restore-original-btn"
                disabled={restoringOriginal || committingToFile}
                onClick={() => setRestoreConfirmOpen(true)}
                className="inline-flex items-center gap-1 px-2 py-0.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 rounded"
              >
                <RotateCcw className="w-2.5 h-2.5" />
                <span>{restoringOriginal ? 'Restoring…' : 'Restore Original'}</span>
              </button>
            ) : (
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => {
                    setRestoreConfirmOpen(false);
                    onRestoreOriginal();
                  }}
                  className="px-2 py-0.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] rounded"
                >
                  Confirm
                </button>
                <button
                  type="button"
                  onClick={() => setRestoreConfirmOpen(false)}
                  className="px-1.5 py-0.5 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded"
                >
                  Cancel
                </button>
              </div>
            )}
          </div>
        )}
      </section>

      {/* Persisted Backend Stack Versions */}
      {stackHistory.length > 0 && (
        <section className="space-y-1.5 pt-3 border-t border-[var(--mm-border)]">
          <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] font-semibold">
            <Clock className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>Saved Snapshots ({stackHistory.length})</span>
          </div>
          <div className="space-y-1 max-h-40 overflow-y-auto">
            {stackHistory.map((st) => (
              <button
                key={st.id}
                type="button"
                onClick={() => onApplyStackVersion(st)}
                className={`w-full text-left px-2.5 py-1.5 border mm-radius flex items-center justify-between gap-2 transition-colors ${
                  st.is_active
                    ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/10'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/70 hover:border-[var(--mm-accent)]'
                }`}
              >
                <div className="min-w-0">
                  <div className="text-[11px] font-medium truncate">
                    v{st.version} · {st.note || st.source}
                  </div>
                  <div className="text-[9px] font-mono-tabular text-[var(--mm-fg-muted)]">
                    {st.created_at.replace('T', ' ').slice(0, 19)}
                  </div>
                </div>
                {st.is_active && (
                  <span className="px-1.5 py-0.5 text-[9px] font-semibold uppercase rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]">
                    Active
                  </span>
                )}
              </button>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
