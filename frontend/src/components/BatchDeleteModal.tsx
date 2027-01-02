import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, HardDrive, Loader2, Trash2, X } from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  BatchDeleteAssetsResponse,
  BatchDeletePreviewRequest,
  BatchDeletePreviewResponse,
  DeleteAssetMode,
} from '../api/types';

export interface BatchDeleteTarget {
  kind: 'selection' | 'rejected';
  assetIds?: number[];
  loadedAssets?: AssetSummary[];
  libraryId?: number | null;
  folderPath?: string | null;
  includeSubfolders?: boolean;
  year?: number | null;
  month?: number | null;
  q?: string | null;
  scopeLabel?: string;
}

export interface BatchDeleteModalProps {
  target: BatchDeleteTarget | null;
  onClose: () => void;
  onCompleted: (result: BatchDeleteAssetsResponse, target: BatchDeleteTarget) => void;
}

export function formatDiskBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function BatchDeleteModal({ target, onClose, onCompleted }: BatchDeleteModalProps) {
  const [mode, setMode] = useState<DeleteAssetMode>('trash');
  const [includeSidecarsAndPairs, setIncludeSidecarsAndPairs] = useState(true);
  const [selectionRejectedOnly, setSelectionRejectedOnly] = useState(false);
  const [selectionMixCounts, setSelectionMixCounts] = useState<{
    total: number;
    rejected: number;
  } | null>(null);
  const [preview, setPreview] = useState<BatchDeletePreviewResponse | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const previewPayload: BatchDeletePreviewRequest | null = useMemo(() => {
    if (!target) return null;
    if (target.kind === 'rejected') {
      return {
        rejected_only: true,
        library_id: target.libraryId ?? null,
        folder_path: target.folderPath ?? null,
        include_subfolders: target.includeSubfolders ?? true,
        year: target.year ?? null,
        month: target.month ?? null,
        q: target.q?.trim() || null,
        include_paired_files: includeSidecarsAndPairs,
        include_sidecars: includeSidecarsAndPairs,
      };
    }
    return {
      asset_ids: target.assetIds ?? [],
      rejected_only: selectionRejectedOnly,
      include_paired_files: includeSidecarsAndPairs,
      include_sidecars: includeSidecarsAndPairs,
    };
  }, [target, includeSidecarsAndPairs, selectionRejectedOnly]);

  // Reset modal controls when opening for a new target
  useEffect(() => {
    if (!target) return;
    setMode('trash');
    setIncludeSidecarsAndPairs(true);
    setSelectionRejectedOnly(false);
    if (target.kind === 'selection' && target.loadedAssets && target.loadedAssets.length > 0) {
      const loadedRej = target.loadedAssets.filter((a) => a.flag === 'reject').length;
      setSelectionMixCounts({
        total: target.assetIds?.length ?? target.loadedAssets.length,
        rejected: loadedRej,
      });
    } else {
      setSelectionMixCounts(null);
    }
    setDeleteError(null);
  }, [target]);

  // Fetch accurate server-side counts, RAW breakdown, sidecar count, and byte total
  useEffect(() => {
    if (!target || !previewPayload) {
      setPreview(null);
      setPreviewError(null);
      setLoadingPreview(false);
      return;
    }
    let cancelled = false;
    setLoadingPreview(true);
    setPreviewError(null);
    apiClient
      .previewBatchDelete(previewPayload)
      .then((res) => {
        if (!cancelled) {
          setPreview(res);
          if (
            target.kind === 'selection' &&
            !previewPayload.rejected_only &&
            typeof res.rejected_count === 'number'
          ) {
            setSelectionMixCounts({
              total: res.total_assets,
              rejected: res.rejected_count,
            });
          }
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setPreview(null);
          setPreviewError(err instanceof Error ? err.message : 'Failed to inspect files for deletion');
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingPreview(false);
      });
    return () => {
      cancelled = true;
    };
  }, [target, previewPayload]);

  // Escape key closes modal unless actively deleting
  useEffect(() => {
    if (!target) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !deleting) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [target, deleting, onClose]);

  if (!target || !previewPayload) return null;

  const fallbackCount = target.kind === 'selection' ? (target.assetIds?.length ?? 0) : 0;
  const fallbackBytes =
    target.kind === 'selection' && target.loadedAssets
      ? target.loadedAssets.reduce((sum, a) => sum + (a.file_size ?? 0), 0)
      : 0;
  const fallbackNames =
    target.kind === 'selection' && target.loadedAssets
      ? target.loadedAssets.slice(0, 6).map((a) => a.filename)
      : [];

  const effectiveCount = preview ? preview.total_assets : fallbackCount;
  const effectiveRawCount = preview ? preview.raw_count : 0;
  const effectiveSidecars = preview ? preview.sidecar_count : 0;
  const effectiveCompanions = preview ? preview.companion_count : 0;
  const effectiveBytes = preview ? preview.total_bytes : fallbackBytes;
  const sampleNames = preview ? preview.sample_filenames : fallbackNames;

  const handleConfirmDelete = async () => {
    if (deleting || effectiveCount === 0) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      const res = await apiClient.batchDeleteAssets({
        ...previewPayload,
        confirm: true,
        mode,
      });
      if (res.deleted_count === 0 && res.failed_count > 0) {
        setDeleteError(res.failed[0]?.error || 'Failed to delete files from disk');
        return;
      }
      onCompleted(res, target);
      onClose();
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : 'Failed to delete files from disk');
    } finally {
      setDeleting(false);
    }
  };

  const hasMixedRejectedSelection = Boolean(
    target.kind === 'selection' &&
      selectionMixCounts &&
      selectionMixCounts.rejected > 0 &&
      selectionMixCounts.rejected < selectionMixCounts.total,
  );
  const nonRejectedInSelection =
    selectionMixCounts ? Math.max(0, selectionMixCounts.total - selectionMixCounts.rejected) : 0;

  const title =
    target.kind === 'rejected'
      ? 'Delete Rejected Photos from Disk'
      : selectionRejectedOnly
        ? `Delete ${effectiveCount.toLocaleString()} Rejected ${effectiveCount === 1 ? 'Photo' : 'Photos'} from Selection`
        : `Delete ${effectiveCount.toLocaleString()} Selected ${effectiveCount === 1 ? 'Photo' : 'Photos'}`;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="batch-delete-modal-title"
      data-testid="batch-delete-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget && !deleting) onClose();
      }}
    >
      <div className="w-full max-w-lg bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] shadow-2xl mm-radius overflow-hidden text-[var(--mm-fg)]">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2 bg-[var(--mm-bg)]/50">
          <div className="flex items-center gap-2 min-w-0">
            <Trash2 className="w-4 h-4 text-[var(--mm-danger)] shrink-0" />
            <h2 id="batch-delete-modal-title" className="text-sm font-semibold truncate">
              {title}
            </h2>
          </div>
          <button
            type="button"
            disabled={deleting}
            aria-label="Close delete dialog"
            onClick={onClose}
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius disabled:opacity-40"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-4 space-y-3.5 text-xs">
          {/* Mixed selection safeguard: let user switch to Rejected Only in 1 click */}
          {hasMixedRejectedSelection && selectionMixCounts && (
            <div
              data-testid="batch-delete-mixed-selection-banner"
              className="p-2.5 border border-amber-400/50 bg-amber-500/10 mm-radius space-y-2"
            >
              <div className="text-[11px] text-amber-200 leading-snug">
                Your selection mixes{' '}
                <strong className="font-semibold text-white">
                  {nonRejectedInSelection.toLocaleString()} kept/unflagged
                </strong>{' '}
                {nonRejectedInSelection === 1 ? 'photo' : 'photos'} with{' '}
                <strong className="font-semibold text-rose-300">
                  {selectionMixCounts.rejected.toLocaleString()} rejected
                </strong>
                . Choose what to delete:
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                <button
                  type="button"
                  disabled={deleting}
                  data-testid="batch-delete-scope-all-selected"
                  aria-pressed={!selectionRejectedOnly}
                  onClick={() => setSelectionRejectedOnly(false)}
                  className={`px-2.5 py-1.5 text-[11px] font-medium border mm-radius transition-colors ${
                    !selectionRejectedOnly
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-fg)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/70 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  All Selected ({selectionMixCounts.total.toLocaleString()})
                </button>
                <button
                  type="button"
                  disabled={deleting}
                  data-testid="batch-delete-scope-rejected-only"
                  aria-pressed={selectionRejectedOnly}
                  onClick={() => setSelectionRejectedOnly(true)}
                  className={`px-2.5 py-1.5 text-[11px] font-semibold border mm-radius transition-colors ${
                    selectionRejectedOnly
                      ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/22 text-[var(--mm-danger)]'
                      : 'border-[var(--mm-danger)]/45 bg-[var(--mm-bg)]/70 text-rose-300 hover:bg-[var(--mm-danger)]/12'
                  }`}
                >
                  Delete Rejected Only ({selectionMixCounts.rejected.toLocaleString()})
                </button>
              </div>
            </div>
          )}

          {/* Summary readout */}
          <div className="p-3 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius space-y-2">
            {target.scopeLabel && (
              <div className="text-[11px] text-[var(--mm-fg-muted)]">
                Scope: <span className="text-[var(--mm-fg)] font-medium">{target.scopeLabel}</span>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                {loadingPreview ? (
                  <span className="inline-flex items-center gap-1.5 text-[var(--mm-fg-muted)]">
                    <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                    Scanning files on disk…
                  </span>
                ) : (
                  <>
                    <span
                      data-testid="batch-delete-count"
                      className="text-sm font-semibold font-mono-tabular text-[var(--mm-fg)]"
                    >
                      {effectiveCount.toLocaleString()} {effectiveCount === 1 ? 'photo' : 'photos'}
                    </span>
                    {effectiveRawCount > 0 && (
                      <span
                        data-testid="batch-delete-raw-count"
                        className="px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] mm-radius"
                      >
                        {effectiveRawCount.toLocaleString()} RAW
                      </span>
                    )}
                    {effectiveCompanions > 0 && (
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        + {effectiveCompanions.toLocaleString()} paired{' '}
                        {effectiveCompanions === 1 ? 'file' : 'files'}
                      </span>
                    )}
                    {effectiveSidecars > 0 && (
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        + {effectiveSidecars.toLocaleString()} sidecar
                        {effectiveSidecars === 1 ? '' : 's'}
                      </span>
                    )}
                  </>
                )}
              </div>

              {effectiveBytes > 0 && (
                <span
                  data-testid="batch-delete-bytes"
                  className="inline-flex items-center gap-1 font-mono-tabular font-semibold text-amber-300"
                >
                  <HardDrive className="w-3.5 h-3.5" />
                  {formatDiskBytes(effectiveBytes)}
                </span>
              )}
            </div>

            {sampleNames.length > 0 && (
              <div className="pt-1 border-t border-[var(--mm-border)]/60 text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular truncate">
                {sampleNames.slice(0, 3).join(', ')}
                {effectiveCount > 3 && ` + ${(effectiveCount - 3).toLocaleString()} more`}
              </div>
            )}
          </div>

          {previewError && (
            <div className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius">
              {previewError}
            </div>
          )}

          {/* Mode selector: OS Trash vs Permanent Delete */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <button
              type="button"
              disabled={deleting}
              data-testid="batch-delete-mode-trash"
              onClick={() => setMode('trash')}
              className={`text-left p-2.5 border mm-radius transition-colors ${
                mode === 'trash'
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12 text-[var(--mm-fg)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg-muted)] hover:border-[var(--mm-fg-muted)]'
              }`}
            >
              <div className="font-semibold text-[var(--mm-fg)]">Move to Trash (Safe)</div>
              <div className="text-[11px] mt-0.5 text-[var(--mm-fg-muted)] leading-snug">
                Moves files to OS Trash on the host so you can recover them if needed.
              </div>
            </button>

            <button
              type="button"
              disabled={deleting}
              data-testid="batch-delete-mode-permanent"
              onClick={() => setMode('permanent')}
              className={`text-left p-2.5 border mm-radius transition-colors ${
                mode === 'permanent'
                  ? 'border-[var(--mm-danger)] bg-[var(--mm-danger)]/15 text-[var(--mm-fg)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg-muted)] hover:border-[var(--mm-danger)]/50'
              }`}
            >
              <div className="font-semibold text-[var(--mm-danger)]">Delete Permanently</div>
              <div className="text-[11px] mt-0.5 text-[var(--mm-fg-muted)] leading-snug">
                Unlinks files directly from disk right away to reclaim storage immediately.
              </div>
            </button>
          </div>

          {/* Sidecar / Live Photo pair toggle */}
          <label className="flex items-start gap-2 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={includeSidecarsAndPairs}
              disabled={deleting}
              data-testid="batch-delete-sidecars-checkbox"
              onChange={(e) => setIncludeSidecarsAndPairs(e.target.checked)}
              className="mt-0.5 accent-[var(--mm-accent)] cursor-pointer"
            />
            <span>
              Also remove paired RAW+JPEG / Live Photo companions and{' '}
              <code className="text-[var(--mm-fg)]">.xmp</code> /{' '}
              <code className="text-[var(--mm-fg)]">.dop</code> sidecars (uncheck to keep paired
              JPEGs when deleting RAWs).
            </span>
          </label>

          {mode === 'permanent' && (
            <div className="flex items-start gap-2 p-2.5 border border-[var(--mm-danger)]/55 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] text-[11px] mm-radius">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>
                Permanent deletion cannot be undone from Mirrormere.{' '}
                {effectiveCount.toLocaleString()} {effectiveCount === 1 ? 'file' : 'files'}
                {effectiveBytes > 0 ? ` (${formatDiskBytes(effectiveBytes)})` : ''} will be unlinked
                from disk immediately.
              </span>
            </div>
          )}

          {deleteError && (
            <div
              role="alert"
              data-testid="batch-delete-error"
              className="p-2.5 border border-[var(--mm-danger)]/55 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)] mm-radius"
            >
              {deleteError}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/40 flex items-center justify-end gap-2">
          <button
            type="button"
            disabled={deleting}
            data-testid="batch-delete-cancel-btn"
            onClick={onClose}
            className="px-3 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
          >
            Cancel
          </button>

          <button
            type="button"
            disabled={deleting || loadingPreview || effectiveCount === 0}
            data-testid="batch-delete-confirm-btn"
            onClick={() => void handleConfirmDelete()}
            className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold mm-radius transition-colors disabled:opacity-40 ${
              mode === 'permanent'
                ? 'bg-[var(--mm-danger)] text-white hover:brightness-110'
                : 'border border-[var(--mm-danger)]/70 bg-[var(--mm-danger)]/18 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/28'
            }`}
          >
            {deleting ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Trash2 className="w-3.5 h-3.5" />
            )}
            <span>
              {deleting
                ? mode === 'permanent'
                  ? 'Deleting…'
                  : 'Moving to Trash…'
                : mode === 'permanent'
                  ? `Permanently Delete ${effectiveCount.toLocaleString()} ${effectiveCount === 1 ? 'File' : 'Files'}`
                  : `Move ${effectiveCount.toLocaleString()} ${effectiveCount === 1 ? 'File' : 'Files'} to Trash`}
            </span>
          </button>
        </div>
      </div>
    </div>
  );
}
