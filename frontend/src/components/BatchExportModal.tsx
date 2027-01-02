import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  FolderOpen,
  ImageDown,
  Loader2,
  Sparkles,
  X,
  Zap,
} from 'lucide-react';
import { foldersApi, type FolderNode, type LibraryFolderRoot } from '../api/folders';
import { studioApi } from '../api/studio';
import type {
  AssetSummary,
  BatchExportDenoiseMode,
  BatchExportStatusResponse,
  GpuWorkerStatusOut,
  Library,
  LocalModelOut,
} from '../api/types';
import { LibraryFolderPickerModal } from './LibraryFolderPickerModal';

export interface BatchExportModalProps {
  open: boolean;
  assets: AssetSummary[];
  libraries: Library[];
  onClose: () => void;
  onExportComplete?: (status: BatchExportStatusResponse) => void;
  onOpenExportedFolder?: (libraryId: number, folderPath: string) => void;
}

const EXPORT_FOLDER_TEMPLATES: Array<{ value: string; label: string }> = [
  { value: '', label: 'Direct (no extra date subfolders)' },
  { value: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}', label: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}' },
  { value: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}', label: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}' },
  { value: '{YYYY}/{Shoot}', label: '{YYYY}/{Shoot}' },
];

function normalizeSubfolder(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '')
    .split('/')
    .filter((s) => s && s !== '.' && s !== '..')
    .join('/');
}

function flattenFolderNodes(nodes: FolderNode[], acc: string[] = []): string[] {
  for (const node of nodes) {
    if (node.path) acc.push(node.path);
    if (node.children?.length) flattenFolderNodes(node.children, acc);
  }
  return acc;
}

function renderExportPathPreview(
  subfolder: string,
  template: string,
  shootName: string,
): string {
  const base = normalizeSubfolder(subfolder);
  const tpl = template.trim();
  if (!tpl) return base;
  const cleanShoot = shootName.trim() || 'Shoot';
  const rendered = tpl
    .replace(/\{YYYY\}/g, '2027')
    .replace(/\{MM\}/g, '01')
    .replace(/\{DD\}/g, '01')
    .replace(/\{Shoot\}/g, cleanShoot)
    .replace(/\/+/g, '/')
    .replace(/^\/+|\/+$/g, '');
  if (!base) return rendered;
  return rendered ? `${base}/${rendered}` : base;
}

export function BatchExportModal({
  open,
  assets,
  libraries,
  onClose,
  onExportComplete,
  onOpenExportedFolder,
}: BatchExportModalProps) {
  const mainLibraries = useMemo(
    () => libraries.filter((l) => l.role !== 'inbox' && !l.is_inbox),
    [libraries],
  );
  const inboxLibraries = useMemo(
    () => libraries.filter((l) => l.role === 'inbox' || Boolean(l.is_inbox)),
    [libraries],
  );

  const [targetLibraryId, setTargetLibraryId] = useState<number>(0);
  const [targetSubfolder, setTargetSubfolder] = useState('');
  const [folderTemplate, setFolderTemplate] = useState('');
  const [shootName, setShootName] = useState('');
  const [subfolderPickerOpen, setSubfolderPickerOpen] = useState(false);
  const [folderTreeLibs, setFolderTreeLibs] = useState<LibraryFolderRoot[]>([]);

  const [format, setFormat] = useState<'jpeg' | 'webp' | 'png'>('jpeg');
  const [quality, setQuality] = useState(92);
  const [maxEdge, setMaxEdge] = useState<string>('');
  const [copyMetadata, setCopyMetadata] = useState(true);

  const [denoiseMode, setDenoiseMode] = useState<BatchExportDenoiseMode>('iso_gated');
  const [minDenoiseIso, setMinDenoiseIso] = useState(1600);
  const [denoiseModelId, setDenoiseModelId] = useState<string>('auto');
  const [denoiseAmount, setDenoiseAmount] = useState(75);
  const [computePreference, setComputePreference] = useState<'auto' | 'homelab_cpu'>('auto');

  const [gpuWorker, setGpuWorker] = useState<GpuWorkerStatusOut | null>(null);
  const [denoiseModels, setDenoiseModels] = useState<LocalModelOut[]>([]);

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [batchId, setBatchId] = useState<string | null>(null);
  const [batchStatus, setBatchStatus] = useState<BatchExportStatusResponse | null>(null);

  const prevOpenRef = useRef(false);
  const onExportCompleteRef = useRef(onExportComplete);
  onExportCompleteRef.current = onExportComplete;

  const photoAssets = useMemo(
    () => assets.filter((a) => a.media_type === 'photo'),
    [assets],
  );
  const rawCount = useMemo(
    () =>
      photoAssets.filter((a) => /\.(arw|dng|cr2|cr3|nef|raf|orf|rw2|pef|srw)$/i.test(a.filename))
        .length,
    [photoAssets],
  );

  const loadMetadata = useCallback(async () => {
    try {
      const [gpu, modelsRes, tree] = await Promise.all([
        studioApi.getGpuWorkerStatus().catch(() => null),
        studioApi.listLocalModels('denoise').catch(() => null),
        foldersApi.getFolderTree().catch(() => null),
      ]);
      if (gpu) setGpuWorker(gpu);
      if (modelsRes?.models) setDenoiseModels(modelsRes.models);
      if (tree?.libraries) setFolderTreeLibs(tree.libraries);
    } catch {
      // ignore non-fatal metadata fetch errors
    }
  }, []);

  // Only reset form/progress state when the modal freshly opens (false -> true).
  // Never reset on `libraries` array refreshes while an export batch is actively running.
  useEffect(() => {
    const justOpened = open && !prevOpenRef.current;
    prevOpenRef.current = open;
    if (!justOpened) return;
    setError(null);
    setBatchId(null);
    setBatchStatus(null);
    setSubmitting(false);
    void loadMetadata();
  }, [open, loadMetadata]);

  // Keep default target library valid if libraries load or change, without touching active batch state.
  useEffect(() => {
    if (!open || libraries.length === 0) return;
    const defaultLib = mainLibraries[0] ?? libraries[0]!;
    setTargetLibraryId((prev) =>
      libraries.some((l) => l.id === prev) ? prev : defaultLib.id,
    );
  }, [open, libraries, mainLibraries]);

  // Poll batch progress every 1.2s while running; tolerate transient network blips.
  useEffect(() => {
    if (!open || !batchId) return;
    let cancelled = false;
    let timer: number | undefined;
    let consecutiveFailures = 0;
    const maxTransientFailures = 8;

    const poll = async () => {
      try {
        const st = await studioApi.getBatchExportStatus(batchId);
        if (cancelled) return;
        consecutiveFailures = 0;
        setError(null);
        setBatchStatus(st);
        setGpuWorker(st.gpu_worker);
        const done = st.queued === 0 && st.running === 0 && st.total > 0;
        if (done) {
          onExportCompleteRef.current?.(st);
          return;
        }
      } catch (err) {
        if (cancelled) return;
        consecutiveFailures += 1;
        const msg = err instanceof Error ? err.message : 'Failed to poll export status';
        if (consecutiveFailures >= maxTransientFailures) {
          setError(msg);
          return;
        }
        setError(`Temporary status poll error (${consecutiveFailures}/${maxTransientFailures}), retrying…`);
        timer = window.setTimeout(() => void poll(), 2500);
        return;
      }
      if (!cancelled) {
        timer = window.setTimeout(() => void poll(), 1200);
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [open, batchId]);

  // Escape closes unless nested picker is open
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !subfolderPickerOpen && !submitting) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, subfolderPickerOpen, submitting, onClose]);

  const existingFoldersForTargetLib = useMemo(() => {
    const root = folderTreeLibs.find((l) => l.library_id === targetLibraryId);
    if (!root) return [];
    return flattenFolderNodes(root.children ?? []);
  }, [folderTreeLibs, targetLibraryId]);

  const installedDenoiseModels = useMemo(
    () => denoiseModels.filter((m) => m.installed),
    [denoiseModels],
  );

  if (!open) return null;

  const targetLib = libraries.find((l) => l.id === targetLibraryId) ?? null;
  const targetLibName = targetLib?.name ?? 'Library';
  const renderedPreview = renderExportPathPreview(targetSubfolder, folderTemplate, shootName);

  const isBatchFinished =
    batchStatus !== null &&
    batchStatus.total > 0 &&
    batchStatus.queued === 0 &&
    batchStatus.running === 0;
  const completedCount = batchStatus ? batchStatus.succeeded + batchStatus.failed : 0;
  const progressPct =
    batchStatus && batchStatus.total > 0
      ? Math.round((completedCount / batchStatus.total) * 100)
      : 0;

  const handleStartExport = async () => {
    if (photoAssets.length === 0 || targetLibraryId <= 0 || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const parsedMaxEdge = maxEdge ? Number(maxEdge) : null;
      const res = await studioApi.batchExportToLibrary({
        asset_ids: photoAssets.map((a) => a.id),
        target_library_id: targetLibraryId,
        target_subfolder: normalizeSubfolder(targetSubfolder),
        folder_template: folderTemplate,
        shoot_name: shootName.trim(),
        format,
        quality,
        max_edge: parsedMaxEdge && parsedMaxEdge >= 320 ? parsedMaxEdge : null,
        denoise_mode: denoiseMode,
        min_denoise_iso: minDenoiseIso,
        denoise_model_id: denoiseModelId === 'auto' ? null : denoiseModelId,
        denoise_amount: denoiseAmount,
        copy_metadata: copyMetadata,
        compute_preference: computePreference,
      });
      setGpuWorker(res.gpu_worker);
      setBatchId(res.batch_id);
      setBatchStatus({
        batch_id: res.batch_id,
        total: res.queued_count,
        queued: res.queued_count,
        running: 0,
        succeeded: 0,
        failed: 0,
        target_library_id: res.target_library_id,
        target_folder: renderedPreview,
        exported_asset_ids: [],
        active_worker: null,
        providers_used: [],
        errors: [],
        gpu_worker: res.gpu_worker,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to start batch export.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-[55] flex items-center justify-center bg-black/75 p-4"
        role="dialog"
        aria-modal="true"
        aria-label="Export Photos to Library"
        data-testid="batch-export-modal"
        onClick={() => {
          if (!submitting) onClose();
        }}
      >
        <div
          className="w-full max-w-2xl max-h-[90vh] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden text-xs text-[var(--mm-fg)]"
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header */}
          <header className="shrink-0 px-5 py-3.5 border-b border-[var(--mm-border)] flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="w-8 h-8 rounded-lg border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-center text-[var(--mm-accent)] shrink-0">
                <ImageDown className="w-4 h-4" />
              </div>
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-[var(--mm-fg)]">
                  Export to Library &amp; Deferred RAW AI Denoise
                </h2>
                <p className="text-[11px] text-[var(--mm-fg-muted)]">
                  {photoAssets.length} selected {photoAssets.length === 1 ? 'photo' : 'photos'}
                  {rawCount > 0 ? ` (${rawCount} RAW)` : ''} · Renders saved edits &amp; ingests directly into your target library
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Batch Export"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </header>

          {/* Body */}
          <div className="flex-1 overflow-y-auto p-5 space-y-4">
            {/* Live GPU Accelerator Status Banner */}
            <div
              data-testid="batch-export-gpu-banner"
              className={`px-3.5 py-2.5 border mm-radius flex items-center justify-between gap-3 ${
                gpuWorker?.online
                  ? 'border-emerald-500/45 bg-emerald-500/10 text-emerald-200'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg-muted)]'
              }`}
            >
              <div className="flex items-center gap-2 min-w-0">
                {gpuWorker?.online ? (
                  <Zap className="w-4 h-4 text-emerald-400 shrink-0" />
                ) : (
                  <Cpu className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                )}
                <div className="min-w-0">
                  {gpuWorker?.online ? (
                    <>
                      <div className="font-semibold text-emerald-300 truncate">
                        GPU Accelerator Online — {gpuWorker.hostname}
                      </div>
                      <div className="text-[11px] text-emerald-200/80 truncate">
                        {gpuWorker.gpu_name || 'GPU'}
                        {gpuWorker.vram_mb ? ` (${Math.round(gpuWorker.vram_mb / 1024)} GB VRAM)` : ''}
                        {gpuWorker.cuda_available ? ' · CUDA active' : ' · CPU mode'}
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="font-medium text-[var(--mm-fg)]">
                        Homelab CPU Mode (ProArt GPU worker offline)
                      </div>
                      <div className="text-[11px]">
                        Homelab runs exports automatically in the background, or bursts to ProArt RTX 4070 whenever online.
                      </div>
                    </>
                  )}
                </div>
              </div>
              {!batchId && (
                <select
                  aria-label="Compute device preference"
                  data-testid="batch-export-compute-select"
                  value={computePreference}
                  onChange={(e) => setComputePreference(e.target.value as 'auto' | 'homelab_cpu')}
                  className="h-7 px-2 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius shrink-0"
                >
                  <option value="auto">Auto (Prefer GPU)</option>
                  <option value="homelab_cpu">Homelab CPU Only</option>
                </select>
              )}
            </div>

            {batchId && batchStatus ? (
              /* Live Export Progress & Completion Screen */
              <div data-testid="batch-export-progress" className="space-y-4 py-2">
                <div className="flex items-center gap-3">
                  {isBatchFinished ? (
                    <CheckCircle2 className="w-7 h-7 text-emerald-400 shrink-0" />
                  ) : (
                    <Loader2 className="w-7 h-7 text-[var(--mm-accent)] animate-spin shrink-0" />
                  )}
                  <div className="min-w-0 flex-1">
                    <h3 className="text-sm font-semibold text-[var(--mm-fg)]">
                      {isBatchFinished
                        ? `Export Complete — ${batchStatus.succeeded} of ${batchStatus.total} Exported`
                        : `Exporting ${completedCount} / ${batchStatus.total} Photos…`}
                    </h3>
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Target: <strong className="text-[var(--mm-fg)]">{targetLibName}</strong>
                      {batchStatus.target_folder ? ` / ${batchStatus.target_folder}` : ''}
                      {batchStatus.providers_used.length > 0
                        ? ` · Rendered via ${batchStatus.providers_used.join(', ')}`
                        : batchStatus.active_worker
                          ? ` · Running on ${batchStatus.active_worker}`
                          : ''}
                    </p>
                  </div>
                  <span className="font-mono-tabular text-sm font-semibold text-[var(--mm-accent)]">
                    {progressPct}%
                  </span>
                </div>

                <div className="h-2 w-full bg-[var(--mm-bg)] border border-[var(--mm-border)] rounded-full overflow-hidden">
                  <div
                    className={`h-full transition-all duration-300 ${
                      isBatchFinished ? 'bg-emerald-400' : 'bg-[var(--mm-accent)]'
                    }`}
                    style={{ width: `${Math.max(4, progressPct)}%` }}
                  />
                </div>

                <div className="grid grid-cols-3 gap-2.5 text-left">
                  <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                    <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Exported</div>
                    <div
                      data-testid="batch-export-succeeded-count"
                      className="text-base font-semibold font-mono-tabular text-emerald-400"
                    >
                      {batchStatus.succeeded}
                    </div>
                  </div>
                  <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                    <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                      In Queue / Active
                    </div>
                    <div className="text-base font-semibold font-mono-tabular text-[var(--mm-fg)]">
                      {batchStatus.queued + batchStatus.running}
                    </div>
                  </div>
                  <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                    <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Failed</div>
                    <div className="text-base font-semibold font-mono-tabular text-[var(--mm-danger)]">
                      {batchStatus.failed}
                    </div>
                  </div>
                </div>

                {batchStatus.errors.length > 0 && (
                  <div className="p-3 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius space-y-1">
                    {batchStatus.errors.slice(0, 5).map((e, idx) => (
                      <div key={idx} className="text-[11px] font-mono-tabular">
                        {e.filename || `Asset ${e.asset_id}`}: {e.error}
                      </div>
                    ))}
                  </div>
                )}

                <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
                  {batchStatus.target_library_id && (
                    <button
                      type="button"
                      data-testid="batch-export-open-folder-btn"
                      onClick={() => {
                        onOpenExportedFolder?.(
                          batchStatus.target_library_id!,
                          batchStatus.target_folder,
                        );
                        onClose();
                      }}
                      className="inline-flex items-center gap-1.5 h-8 px-3.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                    >
                      <FolderOpen className="w-3.5 h-3.5" />
                      <span>Open Exported Folder</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={onClose}
                    className="h-8 px-3.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius"
                  >
                    {isBatchFinished ? 'Done' : 'Run in Background'}
                  </button>
                </div>
              </div>
            ) : (
              /* Configuration Form */
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {/* Destination */}
                <section className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/55 mm-radius space-y-3">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Destination Library
                  </h3>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">Target Library</span>
                    <select
                      aria-label="Export target library"
                      data-testid="batch-export-library-select"
                      value={targetLibraryId}
                      onChange={(e) => {
                        setTargetLibraryId(Number(e.target.value));
                        setTargetSubfolder('');
                      }}
                      className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      {mainLibraries.length > 0 && inboxLibraries.length > 0 ? (
                        <>
                          <optgroup label="Main Libraries">
                            {mainLibraries.map((lib) => (
                              <option key={lib.id} value={lib.id}>
                                {lib.name}
                              </option>
                            ))}
                          </optgroup>
                          <optgroup label="Inbox Libraries">
                            {inboxLibraries.map((lib) => (
                              <option key={lib.id} value={lib.id}>
                                {lib.name} (Inbox)
                              </option>
                            ))}
                          </optgroup>
                        </>
                      ) : (
                        libraries.map((lib) => (
                          <option key={lib.id} value={lib.id}>
                            {lib.name}
                          </option>
                        ))
                      )}
                    </select>
                  </label>

                  <div className="space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)] block">
                      Target Subfolder
                    </span>
                    <div className="flex items-center gap-1.5">
                      <div
                        data-testid="batch-export-subfolder-value"
                        className="flex-1 min-w-0 h-8 px-2.5 flex items-center bg-[var(--mm-bg)] border border-[var(--mm-border)] text-xs font-mono-tabular mm-radius truncate"
                      >
                        {targetSubfolder ? (
                          <span className="text-[var(--mm-fg)] truncate">{targetSubfolder}</span>
                        ) : (
                          <span className="text-[var(--mm-fg-muted)]">Library root</span>
                        )}
                      </div>
                      {targetSubfolder && (
                        <button
                          type="button"
                          aria-label="Clear export subfolder"
                          onClick={() => setTargetSubfolder('')}
                          className="h-8 px-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      )}
                      <button
                        type="button"
                        data-testid="batch-export-choose-subfolder-btn"
                        onClick={() => setSubfolderPickerOpen(true)}
                        className="inline-flex items-center gap-1 h-8 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] shrink-0 mm-radius"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Choose…</span>
                      </button>
                    </div>
                  </div>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">Folder Template</span>
                    <select
                      aria-label="Export folder template"
                      data-testid="batch-export-template-select"
                      value={folderTemplate}
                      onChange={(e) => setFolderTemplate(e.target.value)}
                      className="w-full h-8 px-2 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      {EXPORT_FOLDER_TEMPLATES.map((t) => (
                        <option key={t.value || '__direct__'} value={t.value}>
                          {t.label}
                        </option>
                      ))}
                    </select>
                  </label>

                  {folderTemplate.includes('{Shoot}') && (
                    <label className="block space-y-1">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">Shoot Name</span>
                      <input
                        type="text"
                        value={shootName}
                        onChange={(e) => setShootName(e.target.value)}
                        placeholder="e.g. LifeTeen Retreat"
                        data-testid="batch-export-shoot-name"
                        className="w-full h-8 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                      />
                    </label>
                  )}

                  <div
                    data-testid="batch-export-path-preview"
                    className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/70 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] mm-radius truncate"
                  >
                    {targetLibName} /{' '}
                    <span className="text-[var(--mm-fg)]">
                      {renderedPreview || '(Library root)'}
                    </span>
                  </div>
                </section>

                {/* Format & Deferred RAW AI Denoise */}
                <div className="space-y-4">
                  <section className="p-3.5 border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/5 mm-radius space-y-2.5">
                    <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                      <Sparkles className="w-3.5 h-3.5" />
                      <span>RAW AI Denoise on Export (DxO-style)</span>
                    </div>

                    <label className="block space-y-1">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">Denoise Mode</span>
                      <select
                        aria-label="RAW AI Denoise on export mode"
                        data-testid="batch-export-denoise-mode"
                        value={denoiseMode}
                        onChange={(e) => setDenoiseMode(e.target.value as BatchExportDenoiseMode)}
                        className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                      >
                        <option value="iso_gated">Auto (RAWs ≥ ISO threshold or in recipe)</option>
                        <option value="always">Always denoise all selected RAWs</option>
                        <option value="recipe">Only photos with AI Denoise enabled in Develop</option>
                        <option value="off">Off (fastest — skip AI Denoise)</option>
                      </select>
                    </label>

                    {denoiseMode === 'iso_gated' && (
                      <label className="flex items-center justify-between gap-2 text-[11px] text-[var(--mm-fg-muted)]">
                        <span>Minimum ISO threshold</span>
                        <input
                          type="number"
                          min={0}
                          max={102400}
                          step={100}
                          value={minDenoiseIso}
                          onChange={(e) => setMinDenoiseIso(Math.max(0, Number(e.target.value) || 0))}
                          data-testid="batch-export-min-iso"
                          className="w-24 h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                        />
                      </label>
                    )}

                    {denoiseMode !== 'off' && (
                      <>
                        <label className="block space-y-1">
                          <span className="text-[11px] text-[var(--mm-fg-muted)]">
                            Denoise Model
                          </span>
                          <select
                            aria-label="Denoise model"
                            data-testid="batch-export-denoise-model"
                            value={denoiseModelId}
                            onChange={(e) => setDenoiseModelId(e.target.value)}
                            className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          >
                            <option value="auto">Default (Settings / Recipe)</option>
                            {installedDenoiseModels.map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.name} (Neural ONNX)
                              </option>
                            ))}
                            <option value="builtin_bm3d">Built-in BM3D (Classical Fast)</option>
                          </select>
                        </label>

                        <label className="block space-y-1">
                          <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)]">
                            <span>Default Luminance Strength</span>
                            <span className="font-mono-tabular text-[var(--mm-fg)]">
                              {denoiseAmount}%
                            </span>
                          </div>
                          <input
                            type="range"
                            min={10}
                            max={100}
                            step={5}
                            value={denoiseAmount}
                            onChange={(e) => setDenoiseAmount(Number(e.target.value))}
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                      </>
                    )}
                  </section>

                  <section className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/55 mm-radius space-y-2.5">
                    <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      Output Format &amp; Quality
                    </h3>
                    <div className="grid grid-cols-2 gap-2">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">Format</span>
                        <select
                          value={format}
                          onChange={(e) => setFormat(e.target.value as 'jpeg' | 'webp' | 'png')}
                          data-testid="batch-export-format-select"
                          className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="jpeg">JPEG (.jpg)</option>
                          <option value="webp">WebP (.webp)</option>
                          <option value="png">PNG (.png)</option>
                        </select>
                      </label>
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">Max Long Edge</span>
                        <select
                          value={maxEdge}
                          onChange={(e) => setMaxEdge(e.target.value)}
                          data-testid="batch-export-max-edge"
                          className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="">Full Resolution</option>
                          <option value="4096">4096 px (4K)</option>
                          <option value="2560">2560 px (Web HD)</option>
                          <option value="2048">2048 px (Social)</option>
                        </select>
                      </label>
                    </div>

                    {format !== 'png' && (
                      <label className="block space-y-1">
                        <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)]">
                          <span>Quality</span>
                          <span className="font-mono-tabular text-[var(--mm-fg)]">{quality}</span>
                        </div>
                        <input
                          type="range"
                          min={60}
                          max={100}
                          step={1}
                          value={quality}
                          onChange={(e) => setQuality(Number(e.target.value))}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>
                    )}

                    <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={copyMetadata}
                        onChange={(e) => setCopyMetadata(e.target.checked)}
                        className="accent-[var(--mm-accent)]"
                      />
                      <span>Carry over star rating, pick status, caption &amp; tags</span>
                    </label>
                  </section>
                </div>
              </div>
            )}

            {error && (
              <div
                data-testid="batch-export-error"
                className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius"
              >
                <AlertCircle className="w-4 h-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}
          </div>

          {/* Footer (shown during config) */}
          {!batchId && (
            <footer className="shrink-0 px-5 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex items-center justify-between gap-3">
              <span className="text-[11px] text-[var(--mm-fg-muted)]">
                Originals stay untouched in their source library.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={submitting}
                  onClick={onClose}
                  className="h-8 px-3 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  data-testid="batch-export-start-btn"
                  disabled={submitting || photoAssets.length === 0 || targetLibraryId <= 0}
                  onClick={() => void handleStartExport()}
                  className="inline-flex items-center gap-1.5 h-8 px-4 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                >
                  {submitting ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <ImageDown className="w-3.5 h-3.5" />
                  )}
                  <span>
                    Export {photoAssets.length} {photoAssets.length === 1 ? 'Photo' : 'Photos'}
                  </span>
                </button>
              </div>
            </footer>
          )}
        </div>
      </div>

      <LibraryFolderPickerModal
        isOpen={subfolderPickerOpen}
        libraryId={targetLibraryId}
        libraryName={targetLibName}
        libraryRootPath={targetLib?.root_path}
        libraries={libraries.map((l) => ({
          id: l.id,
          name: l.role === 'inbox' || l.is_inbox ? `${l.name} (Inbox)` : l.name,
          root_path: l.root_path,
        }))}
        currentFolder={targetSubfolder}
        existingFolders={existingFoldersForTargetLib}
        title="Choose Export Destination Folder"
        confirmLabel="Use This Folder"
        onSelect={(folderPath) => {
          setTargetSubfolder(normalizeSubfolder(folderPath));
          setSubfolderPickerOpen(false);
        }}
        onSelectWithLibrary={(libId, folderPath) => {
          setTargetLibraryId(libId);
          setTargetSubfolder(normalizeSubfolder(folderPath));
          setSubfolderPickerOpen(false);
        }}
        onClose={() => setSubfolderPickerOpen(false)}
      />
    </>
  );
}
