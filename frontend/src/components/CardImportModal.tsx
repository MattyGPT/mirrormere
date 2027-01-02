import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  FolderOpen,
  HardDrive,
  Image,
  Loader2,
  RefreshCw,
  Sliders,
  Sparkles,
  Upload,
  Video,
  X,
} from 'lucide-react';
import { studioApi } from '../api/studio';
import type {
  EditPresetOut,
  Library,
  RemovableVolumeOut,
  SdImportExecuteResponse,
  SdImportScanResponse,
} from '../api/types';

export interface CardImportModalProps {
  open: boolean;
  onClose: () => void;
  libraries: Library[];
  onImportComplete?: (result: SdImportExecuteResponse) => void;
  onOpenImportedFolder?: (libraryId: number, folderPath: string) => void;
}

const FOLDER_TEMPLATES: Array<{ value: string; label: string; example: string }> = [
  {
    value: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}',
    label: 'Year / Month / Date',
    example: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}',
  },
  {
    value: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}',
    label: 'Year / Date + Shoot Name',
    example: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}',
  },
  {
    value: '{YYYY}/{Shoot}',
    label: 'Year / Shoot Name',
    example: '{YYYY}/{Shoot}',
  },
];

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

function renderTemplatePreview(template: string, dateStr: string, shootName: string): string {
  const safeDate = /^\d{4}-\d{2}-\d{2}$/.test(dateStr) ? dateStr : '2026-10-14';
  const [yyyy, mm, dd] = safeDate.split('-');
  const cleanShoot = shootName.trim() || 'Camera Shoot';
  return template
    .replace(/\{YYYY\}/g, yyyy ?? '2026')
    .replace(/\{MM\}/g, mm ?? '10')
    .replace(/\{DD\}/g, dd ?? '14')
    .replace(/\{Shoot\}/g, cleanShoot)
    .replace(/\s+\//g, '/')
    .replace(/\/+/g, '/')
    .trim();
}

function deriveImportedFolderFromResult(
  result: SdImportExecuteResponse,
  fallbackPath: string,
): string {
  for (const item of result.items ?? []) {
    const dir = item.target_dir ?? item.folder_path ?? item.dir_path;
    if (typeof dir === 'string' && dir.trim()) {
      return dir.trim().replace(/^\/+|\/+$/g, '');
    }
    const rel = item.target_rel_path ?? item.rel_path;
    if (typeof rel === 'string' && rel.includes('/')) {
      return rel.slice(0, rel.lastIndexOf('/')).replace(/^\/+|\/+$/g, '');
    }
  }
  return fallbackPath;
}

export function CardImportModal({
  open,
  onClose,
  libraries,
  onImportComplete,
  onOpenImportedFolder,
}: CardImportModalProps) {
  const [volumes, setVolumes] = useState<RemovableVolumeOut[]>([]);
  const [loadingVolumes, setLoadingVolumes] = useState(false);
  const [volumesError, setVolumesError] = useState<string | null>(null);

  const [sourceDir, setSourceDir] = useState('');
  const [includeVideos, setIncludeVideos] = useState(true);

  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [scanResult, setScanResult] = useState<SdImportScanResponse | null>(null);
  const [expandedDates, setExpandedDates] = useState<Set<string>>(() => new Set());
  const [selectedPaths, setSelectedPaths] = useState<Set<string>>(() => new Set());
  const [skipDuplicates, setSkipDuplicates] = useState(true);

  // Target & naming
  const mainLibraries = useMemo(() => {
    const mains = libraries.filter((l) => l.role !== 'inbox' && !l.is_inbox);
    return mains.length > 0 ? mains : libraries;
  }, [libraries]);

  const [targetLibraryId, setTargetLibraryId] = useState<number>(0);
  const [folderTemplate, setFolderTemplate] = useState<string>(FOLDER_TEMPLATES[1]!.value);
  const [shootName, setShootName] = useState('');
  const [normalizeFilenames, setNormalizeFilenames] = useState(false);

  // Batch Develop on Import
  const [presets, setPresets] = useState<EditPresetOut[]>([]);
  const [presetSelection, setPresetSelection] = useState<string>('none');
  const [autoHorizon, setAutoHorizon] = useState(false);
  const [enqueueAiDenoise, setEnqueueAiDenoise] = useState(false);
  const [minDenoiseIso, setMinDenoiseIso] = useState(1600);

  // Execution state
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [importResult, setImportResult] = useState<SdImportExecuteResponse | null>(null);

  const houseStylePreset = useMemo(
    () => presets.find((p) => p.is_house_style) ?? null,
    [presets],
  );

  const loadVolumes = useCallback(async () => {
    setLoadingVolumes(true);
    setVolumesError(null);
    try {
      const res = await studioApi.listImportVolumes();
      setVolumes(res.volumes ?? []);
    } catch (err) {
      setVolumesError(
        err instanceof Error ? err.message : 'Could not detect removable volumes.',
      );
    } finally {
      setLoadingVolumes(false);
    }
  }, []);

  const loadPresets = useCallback(async () => {
    try {
      const list = await studioApi.listEditPresets();
      setPresets(list ?? []);
    } catch {
      setPresets([]);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setImportResult(null);
    setImportError(null);
    setScanError(null);
    if (mainLibraries.length > 0) {
      setTargetLibraryId((prev) =>
        mainLibraries.some((l) => l.id === prev) ? prev : mainLibraries[0]!.id,
      );
    }
    void loadVolumes();
    void loadPresets();
  }, [open, loadVolumes, loadPresets, mainLibraries]);

  // Close on Escape (unless mid-import)
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !importing) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, importing, onClose]);

  const runScan = useCallback(
    async (dirToScan: string, withVideos: boolean = includeVideos) => {
      const trimmed = dirToScan.trim();
      if (!trimmed) return;
      setSourceDir(trimmed);
      setScanning(true);
      setScanError(null);
      setImportResult(null);
      setImportError(null);
      try {
        const res = await studioApi.scanImportSource({
          source_dir: trimmed,
          include_videos: withVideos,
        });
        setScanResult(res);
        const initialSelected = new Set<string>();
        for (const f of res.files ?? []) {
          if (!f.already_imported) {
            initialSelected.add(f.rel_path);
          }
        }
        // If all files are already imported, still select all so user can uncheck skip duplicates if desired
        if (initialSelected.size === 0 && (res.files ?? []).length > 0) {
          for (const f of res.files) {
            initialSelected.add(f.rel_path);
          }
        }
        setSelectedPaths(initialSelected);
        // Auto-expand first date group for immediate visibility
        if (res.date_groups && res.date_groups.length > 0) {
          setExpandedDates(new Set([res.date_groups[0]!.date]));
        } else {
          setExpandedDates(new Set());
        }
      } catch (err) {
        setScanResult(null);
        setScanError(err instanceof Error ? err.message : 'Failed to scan source directory.');
      } finally {
        setScanning(false);
      }
    },
    [includeVideos],
  );

  const toggleDateExpanded = (date: string) => {
    setExpandedDates((prev) => {
      const next = new Set(prev);
      if (next.has(date)) next.delete(date);
      else next.add(date);
      return next;
    });
  };

  const toggleFileSelected = (relPath: string) => {
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(relPath)) next.delete(relPath);
      else next.add(relPath);
      return next;
    });
  };

  const toggleDateGroupSelected = (files: Array<{ rel_path: string; already_imported: boolean }>) => {
    const eligible = skipDuplicates
      ? files.filter((f) => !f.already_imported)
      : files;
    const paths = eligible.map((f) => f.rel_path);
    if (paths.length === 0) return;
    setSelectedPaths((prev) => {
      const allSelected = paths.every((p) => prev.has(p));
      const next = new Set(prev);
      if (allSelected) {
        for (const p of paths) next.delete(p);
      } else {
        for (const p of paths) next.add(p);
      }
      return next;
    });
  };

  const filesToImport = useMemo(() => {
    if (!scanResult) return [];
    return (scanResult.files ?? []).filter((f) => {
      if (!selectedPaths.has(f.rel_path)) return false;
      if (skipDuplicates && f.already_imported) return false;
      return true;
    });
  }, [scanResult, selectedPaths, skipDuplicates]);

  const previewDate = scanResult?.date_groups?.[0]?.date ?? '2026-10-14';
  const renderedFolderPreview = useMemo(
    () => renderTemplatePreview(folderTemplate, previewDate, shootName),
    [folderTemplate, previewDate, shootName],
  );

  const handleExecuteImport = async () => {
    if (!scanResult || targetLibraryId <= 0 || filesToImport.length === 0 || importing) {
      return;
    }
    setImporting(true);
    setImportError(null);
    try {
      const applyHouseStyle = presetSelection === 'house_style';
      const selectedPresetId =
        presetSelection.startsWith('preset:') ? Number(presetSelection.slice('preset:'.length)) : null;

      const result = await studioApi.executeCardImport({
        source_dir: scanResult.source_dir,
        target_library_id: targetLibraryId,
        selected_rel_paths: filesToImport.map((f) => f.rel_path),
        skip_duplicates: skipDuplicates,
        folder_template: folderTemplate,
        shoot_name: shootName.trim(),
        normalize_filenames: normalizeFilenames,
        include_videos: includeVideos,
        apply_house_style: applyHouseStyle,
        preset_id: selectedPresetId,
        auto_horizon: autoHorizon,
        enqueue_ai_denoise: enqueueAiDenoise,
        min_denoise_iso: enqueueAiDenoise ? minDenoiseIso : undefined,
        enqueue_downstream: true,
      });
      setImportResult(result);
      onImportComplete?.(result);
    } catch (err) {
      setImportError(err instanceof Error ? err.message : 'Card import failed.');
    } finally {
      setImporting(false);
    }
  };

  if (!open) return null;

  const targetLibName =
    mainLibraries.find((l) => l.id === targetLibraryId)?.name ?? 'Library';
  const importedFolderPath = importResult
    ? deriveImportedFolderFromResult(importResult, renderedFolderPreview)
    : renderedFolderPreview;

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Import from SD Card or Camera"
      data-testid="card-import-modal"
      onClick={() => {
        if (!importing) onClose();
      }}
    >
      <div
        className="w-full max-w-4xl max-h-[90vh] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden text-xs text-[var(--mm-fg)]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <header className="shrink-0 px-5 py-3.5 border-b border-[var(--mm-border)] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-8 h-8 rounded-lg border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-center text-[var(--mm-accent)] shrink-0">
              <Camera className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-[var(--mm-fg)]">
                SD Card &amp; Camera Shoot Importer
              </h2>
              <p className="text-[11px] text-[var(--mm-fg-muted)]">
                Read-only pre-scan, duplicate detection, structured filing, and Batch Develop on Import
              </p>
            </div>
          </div>

          <button
            type="button"
            disabled={importing}
            onClick={onClose}
            aria-label="Close SD Card Importer"
            className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-40"
          >
            <X className="w-4 h-4" />
          </button>
        </header>

        {/* Body */}
        {importResult ? (
          /* Summary Screen */
          <div
            data-testid="card-import-summary"
            className="flex-1 overflow-y-auto p-6 flex flex-col items-center justify-center text-center space-y-5"
          >
            <div className="w-12 h-12 rounded-full border border-emerald-500/45 bg-emerald-500/15 flex items-center justify-center text-emerald-400">
              <CheckCircle2 className="w-6 h-6" />
            </div>
            <div className="space-y-1">
              <h3 className="text-base font-semibold text-[var(--mm-fg)]">
                Import Complete — {importResult.imported_count}{' '}
                {importResult.imported_count === 1 ? 'File' : 'Files'} Imported
              </h3>
              <p className="text-xs text-[var(--mm-fg-muted)]">
                Copied {formatBytes(importResult.bytes_copied)} into{' '}
                <strong className="text-[var(--mm-fg)]">{targetLibName}</strong>
                {importedFolderPath ? ` / ${importedFolderPath}` : ''}.
              </p>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 w-full max-w-2xl text-left">
              <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Imported</div>
                <div
                  data-testid="card-import-summary-imported"
                  className="text-lg font-semibold font-mono-tabular text-emerald-400"
                >
                  {importResult.imported_count}
                </div>
              </div>
              <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                  Skipped Duplicates
                </div>
                <div
                  data-testid="card-import-summary-skipped"
                  className="text-lg font-semibold font-mono-tabular text-[var(--mm-fg)]"
                >
                  {importResult.skipped_duplicate_count}
                </div>
              </div>
              <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                  Presets / Horizon
                </div>
                <div className="text-lg font-semibold font-mono-tabular text-[var(--mm-accent)]">
                  {importResult.preset_applied_count} / {importResult.horizon_adjusted_count}
                </div>
              </div>
              <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                  AI Denoise Queued
                </div>
                <div
                  data-testid="card-import-summary-denoise"
                  className="text-lg font-semibold font-mono-tabular text-purple-300"
                >
                  {importResult.denoise_queued_count}
                </div>
              </div>
            </div>

            {importResult.failed_count > 0 && (
              <div className="w-full max-w-2xl p-3 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-left text-[var(--mm-danger)] mm-radius space-y-1">
                <div className="font-semibold">
                  {importResult.failed_count} file(s) could not be imported:
                </div>
                {importResult.errors.slice(0, 5).map((errObj, idx) => (
                  <div key={idx} className="text-[11px] font-mono-tabular">
                    {errObj.rel_path ?? errObj.file ?? 'File'}: {errObj.error ?? JSON.stringify(errObj)}
                  </div>
                ))}
              </div>
            )}

            <div className="flex flex-wrap items-center justify-center gap-2.5 pt-2">
              <button
                type="button"
                data-testid="card-import-open-folder-btn"
                onClick={() => {
                  onOpenImportedFolder?.(importResult.target_library_id, importedFolderPath);
                  onClose();
                }}
                className="inline-flex items-center gap-1.5 h-9 px-4 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
              >
                <FolderOpen className="w-4 h-4" />
                <span>Open Imported Folder</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setImportResult(null);
                  setScanResult(null);
                }}
                className="h-9 px-3.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
              >
                Import Another Card
              </button>
              <button
                type="button"
                onClick={onClose}
                className="h-9 px-3.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Done
              </button>
            </div>
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto p-5 grid grid-cols-1 lg:grid-cols-12 gap-5">
            {/* Left Column: Detected Volumes + Source + Date-Grouped Pre-Scan */}
            <div className="lg:col-span-7 space-y-4">
              {/* Detected Volumes */}
              <section className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Detected SD Cards &amp; Camera Volumes
                  </h3>
                  <button
                    type="button"
                    data-testid="card-import-refresh-volumes"
                    disabled={loadingVolumes}
                    onClick={() => void loadVolumes()}
                    className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                  >
                    <RefreshCw className={`w-3 h-3 ${loadingVolumes ? 'animate-spin' : ''}`} />
                    <span>Refresh</span>
                  </button>
                </div>

                {volumesError && (
                  <div className="px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius">
                    {volumesError}
                  </div>
                )}

                {loadingVolumes && volumes.length === 0 ? (
                  <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius flex items-center gap-2 text-[var(--mm-fg-muted)]">
                    <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                    <span>Scanning removable media…</span>
                  </div>
                ) : volumes.length === 0 ? (
                  <div
                    data-testid="card-import-no-volumes"
                    className="p-3 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 text-[var(--mm-fg-muted)] mm-radius"
                  >
                    No removable SD cards or DCIM volumes detected. Insert a card and click{' '}
                    <strong>Refresh</strong>, or enter a custom folder path below.
                  </div>
                ) : (
                  <div className="space-y-2" data-testid="card-import-volumes-list">
                    {volumes.map((vol) => {
                      const volPath = vol.dcim_path || vol.path;
                      const isActive = sourceDir === volPath || sourceDir === vol.path;
                      const usedPct =
                        vol.total_bytes > 0
                          ? Math.min(100, Math.round((vol.used_bytes / vol.total_bytes) * 100))
                          : 0;
                      return (
                        <button
                          key={vol.path}
                          type="button"
                          data-testid={`card-import-volume-${vol.label}`}
                          onClick={() => void runScan(volPath)}
                          className={`w-full text-left p-3 border transition-colors mm-radius space-y-1.5 ${
                            isActive
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/10'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)]/60'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <HardDrive className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                              <span className="font-semibold text-[var(--mm-fg)] truncate">
                                {vol.label}
                              </span>
                              {vol.has_dcim && (
                                <span className="px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius">
                                  DCIM
                                </span>
                              )}
                            </div>
                            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
                              ~{vol.media_count_estimate.toLocaleString()} items
                            </span>
                          </div>
                          <div className="flex items-center justify-between gap-2 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            <span className="truncate">{volPath}</span>
                            <span className="shrink-0">
                              {formatBytes(vol.used_bytes)} used · {formatBytes(vol.free_bytes)} free
                            </span>
                          </div>
                          <div className="h-1.5 w-full bg-[var(--mm-bg-elevated)] rounded overflow-hidden">
                            <div
                              className="h-full bg-[var(--mm-accent)]"
                              style={{ width: `${usedPct}%` }}
                            />
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}

                {/* Custom Folder Path Input */}
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void runScan(sourceDir);
                  }}
                  className="flex flex-wrap items-center gap-2 pt-1"
                >
                  <input
                    type="text"
                    spellCheck={false}
                    value={sourceDir}
                    onChange={(e) => setSourceDir(e.target.value)}
                    placeholder="/run/media/user/EOS_DIGITAL/DCIM or custom folder path…"
                    aria-label="Custom import folder path"
                    data-testid="card-import-custom-path"
                    className="flex-1 min-w-[200px] h-8 px-2.5 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={includeVideos}
                      onChange={(e) => setIncludeVideos(e.target.checked)}
                      data-testid="card-import-include-videos"
                      className="accent-[var(--mm-accent)]"
                    />
                    <span>Include videos</span>
                  </label>
                  <button
                    type="submit"
                    disabled={scanning || !sourceDir.trim()}
                    data-testid="card-import-scan-btn"
                    className="inline-flex items-center gap-1.5 h-8 px-3 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-45 mm-radius"
                  >
                    {scanning && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                    <span>Scan Source</span>
                  </button>
                </form>

                {scanError && (
                  <div
                    data-testid="card-import-scan-error"
                    className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius"
                  >
                    <AlertCircle className="w-4 h-4 shrink-0" />
                    <span>{scanError}</span>
                  </div>
                )}
              </section>

              {/* Pre-Scan Summary & Date-Grouped Expandable Preview */}
              {scanResult && (
                <section
                  data-testid="card-import-scan-preview"
                  className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius overflow-hidden"
                >
                  <div className="px-3.5 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5 font-mono-tabular text-[11px]">
                        <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                          <Image className="w-3 h-3 inline mr-1 text-[var(--mm-accent)]" />
                          {scanResult.raw_count} RAW
                        </span>
                        <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                          {scanResult.jpeg_count} JPEG
                        </span>
                        <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                          <Video className="w-3 h-3 inline mr-1 text-[var(--mm-accent)]" />
                          {scanResult.video_count} Video
                        </span>
                        {scanResult.raw_jpeg_pair_count > 0 && (
                          <span
                            data-testid="card-import-pair-count"
                            className="px-2 py-0.5 border border-sky-500/40 bg-sky-500/12 text-sky-300 mm-radius"
                          >
                            {scanResult.raw_jpeg_pair_count} RAW+JPEG pairs
                          </span>
                        )}
                      </div>
                      <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                        {formatBytes(scanResult.new_bytes)} new / {formatBytes(scanResult.total_bytes)}
                      </span>
                    </div>

                    <label className="inline-flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={skipDuplicates}
                        onChange={(e) => setSkipDuplicates(e.target.checked)}
                        data-testid="card-import-skip-duplicates"
                        className="accent-[var(--mm-accent)]"
                      />
                      <span>
                        Skip already imported duplicates ({scanResult.duplicate_files})
                      </span>
                    </label>
                  </div>

                  {/* Date Groups */}
                  <div
                    data-testid="card-import-date-groups"
                    className="max-h-64 overflow-y-auto divide-y divide-[var(--mm-border)]/60"
                  >
                    {scanResult.date_groups.length === 0 ? (
                      <div className="p-4 text-center text-[var(--mm-fg-muted)]">
                        No media files found in this directory.
                      </div>
                    ) : (
                      scanResult.date_groups.map((group) => {
                        const expanded = expandedDates.has(group.date);
                        const eligible = skipDuplicates
                          ? group.files.filter((f) => !f.already_imported)
                          : group.files;
                        const selectedInGroup = eligible.filter((f) =>
                          selectedPaths.has(f.rel_path),
                        ).length;
                        const allChecked =
                          eligible.length > 0 && selectedInGroup === eligible.length;

                        return (
                          <div key={group.date} data-testid={`card-import-date-group-${group.date}`}>
                            <div className="flex items-center justify-between gap-2 px-3 py-2 hover:bg-[var(--mm-bg-elevated)]/60">
                              <div className="flex items-center gap-2 min-w-0">
                                <button
                                  type="button"
                                  onClick={() => toggleDateExpanded(group.date)}
                                  aria-label={
                                    expanded ? `Collapse ${group.date}` : `Expand ${group.date}`
                                  }
                                  data-testid={`card-import-toggle-date-${group.date}`}
                                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                                >
                                  {expanded ? (
                                    <ChevronDown className="w-3.5 h-3.5" />
                                  ) : (
                                    <ChevronRight className="w-3.5 h-3.5" />
                                  )}
                                </button>
                                <input
                                  type="checkbox"
                                  checked={allChecked}
                                  disabled={eligible.length === 0}
                                  onChange={() => toggleDateGroupSelected(group.files)}
                                  aria-label={`Select all files from ${group.date}`}
                                  className="accent-[var(--mm-accent)]"
                                />
                                <span className="font-mono-tabular font-semibold text-[var(--mm-fg)]">
                                  {group.date}
                                </span>
                                <span className="text-[11px] text-[var(--mm-fg-muted)]">
                                  {group.new_count} new
                                  {group.duplicate_count > 0
                                    ? ` · ${group.duplicate_count} dup`
                                    : ''}
                                </span>
                              </div>
                              <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                                {formatBytes(group.total_bytes)}
                              </span>
                            </div>

                            {expanded && (
                              <div className="px-6 pb-2 space-y-1 bg-[var(--mm-bg)]/50">
                                {group.files.map((file) => {
                                  const disabled = skipDuplicates && file.already_imported;
                                  const checked = !disabled && selectedPaths.has(file.rel_path);
                                  return (
                                    <label
                                      key={file.rel_path}
                                      className={`flex items-center justify-between gap-2 py-1 text-[11px] ${
                                        disabled ? 'opacity-50' : 'cursor-pointer'
                                      }`}
                                    >
                                      <span className="flex items-center gap-2 min-w-0">
                                        <input
                                          type="checkbox"
                                          checked={checked}
                                          disabled={disabled}
                                          onChange={() => toggleFileSelected(file.rel_path)}
                                          className="accent-[var(--mm-accent)]"
                                        />
                                        <span className="font-mono-tabular truncate text-[var(--mm-fg)]">
                                          {file.filename}
                                        </span>
                                        {file.is_raw && (
                                          <span className="px-1 py-0.2 text-[9px] font-semibold border border-[var(--mm-accent)]/45 text-[var(--mm-accent)] rounded">
                                            RAW
                                          </span>
                                        )}
                                        {file.pair_rel_path && (
                                          <span className="px-1 py-0.2 text-[9px] border border-sky-500/40 text-sky-300 rounded">
                                            +JPEG
                                          </span>
                                        )}
                                        {file.already_imported && (
                                          <span className="px-1 py-0.2 text-[9px] border border-amber-500/45 bg-amber-500/12 text-amber-300 rounded">
                                            Already imported
                                          </span>
                                        )}
                                      </span>
                                      <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                                        {file.iso ? `ISO ${file.iso} · ` : ''}
                                        {formatBytes(file.file_size)}
                                      </span>
                                    </label>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                </section>
              )}
            </div>

            {/* Right Column: Destination, Naming & Batch Develop on Import */}
            <div className="lg:col-span-5 space-y-4">
              {/* Destination & Naming */}
              <section className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/55 mm-radius space-y-3">
                <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Destination &amp; Organization
                </h3>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">Target Library</span>
                  <select
                    aria-label="Target library"
                    data-testid="card-import-library-select"
                    value={targetLibraryId}
                    onChange={(e) => setTargetLibraryId(Number(e.target.value))}
                    className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  >
                    {mainLibraries.map((lib) => (
                      <option key={lib.id} value={lib.id}>
                        {lib.name}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">Folder Template</span>
                  <select
                    aria-label="Folder template"
                    data-testid="card-import-folder-template"
                    value={folderTemplate}
                    onChange={(e) => setFolderTemplate(e.target.value)}
                    className="w-full h-8 px-2 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  >
                    {FOLDER_TEMPLATES.map((tpl) => (
                      <option key={tpl.value} value={tpl.value}>
                        {tpl.value}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">Shoot Name</span>
                  <input
                    type="text"
                    value={shootName}
                    onChange={(e) => setShootName(e.target.value)}
                    placeholder="e.g. Evie's 11th Birthday or Kyoto Autumn"
                    aria-label="Shoot name"
                    data-testid="card-import-shoot-name"
                    className="w-full h-8 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                </label>

                <div
                  data-testid="card-import-folder-preview"
                  className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/70 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] mm-radius truncate"
                >
                  {targetLibName} / <span className="text-[var(--mm-fg)]">{renderedFolderPreview}</span>
                </div>

                <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none pt-0.5">
                  <input
                    type="checkbox"
                    checked={normalizeFilenames}
                    onChange={(e) => setNormalizeFilenames(e.target.checked)}
                    data-testid="card-import-normalize-filenames"
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Normalize filenames (YYYYMMDD-HHMMSS_Camera)</span>
                </label>
              </section>

              {/* Batch Develop on Import */}
              <section
                data-testid="card-import-batch-develop"
                className="p-3.5 border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/5 mm-radius space-y-3"
              >
                <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                  <Sliders className="w-3.5 h-3.5" />
                  <span>Batch Develop on Import</span>
                </div>

                <label className="block space-y-1">
                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                    Apply House Style / Preset
                  </span>
                  <select
                    aria-label="Apply House Style or Preset"
                    data-testid="card-import-preset-select"
                    value={presetSelection}
                    onChange={(e) => setPresetSelection(e.target.value)}
                    className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  >
                    <option value="none">None (keep camera defaults)</option>
                    <option value="house_style">
                      House Style{houseStylePreset ? ` (${houseStylePreset.name})` : ''}
                    </option>
                    {presets.map((preset) => (
                      <option key={preset.id} value={`preset:${preset.id}`}>
                        {preset.name} ({preset.category})
                      </option>
                    ))}
                  </select>
                </label>

                <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={autoHorizon}
                    onChange={(e) => setAutoHorizon(e.target.checked)}
                    data-testid="card-import-auto-horizon"
                    className="accent-[var(--mm-accent)]"
                  />
                  <Compass className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                  <span>Auto-Straighten Horizon</span>
                </label>

                <div className="space-y-2">
                  <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={enqueueAiDenoise}
                      onChange={(e) => setEnqueueAiDenoise(e.target.checked)}
                      data-testid="card-import-ai-denoise"
                      className="accent-[var(--mm-accent)]"
                    />
                    <Sparkles className="w-3.5 h-3.5 text-purple-300 shrink-0" />
                    <span>Queue RAW AI Denoise</span>
                  </label>

                  {enqueueAiDenoise && (
                    <label className="flex items-center gap-2 pl-6 text-[11px] text-[var(--mm-fg-muted)]">
                      <span>for RAWs with ISO &gt;=</span>
                      <input
                        type="number"
                        min={100}
                        max={102400}
                        step={100}
                        value={minDenoiseIso}
                        onChange={(e) =>
                          setMinDenoiseIso(Math.max(100, Number(e.target.value) || 1600))
                        }
                        aria-label="Minimum ISO for RAW AI Denoise"
                        data-testid="card-import-denoise-iso"
                        className="w-24 h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                      />
                    </label>
                  )}
                </div>
              </section>

              {importError && (
                <div
                  data-testid="card-import-error"
                  className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius"
                >
                  <AlertCircle className="w-4 h-4 shrink-0" />
                  <span>{importError}</span>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Footer */}
        {!importResult && (
          <footer className="shrink-0 px-5 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
              {importing ? (
                <span className="inline-flex items-center gap-2 text-[var(--mm-accent)]">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Importing {filesToImport.length} files &amp; queuing Batch Develop…</span>
                </span>
              ) : scanResult ? (
                <span>
                  <strong className="text-[var(--mm-fg)]">{filesToImport.length}</strong>{' '}
                  {filesToImport.length === 1 ? 'file' : 'files'} selected to import
                </span>
              ) : (
                <span>Select a detected SD card or scan a folder to preview</span>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={importing}
                onClick={onClose}
                className="h-8 px-3 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-45 mm-radius"
              >
                Cancel
              </button>
              <button
                type="button"
                data-testid="card-import-execute-btn"
                disabled={
                  importing ||
                  !scanResult ||
                  filesToImport.length === 0 ||
                  targetLibraryId <= 0
                }
                onClick={() => void handleExecuteImport()}
                className="inline-flex items-center gap-1.5 h-8 px-4 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 transition-opacity mm-radius"
              >
                {importing ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Upload className="w-3.5 h-3.5" />
                )}
                <span>
                  {importing
                    ? 'Importing…'
                    : `Import ${filesToImport.length} ${filesToImport.length === 1 ? 'File' : 'Files'}`}
                </span>
              </button>
            </div>
          </footer>
        )}
      </div>
    </div>
  );
}
