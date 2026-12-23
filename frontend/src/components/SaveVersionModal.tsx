import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FolderOpen,
  ImageDown,
  ShieldCheck,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  RenderVersionDestination,
  RenderVersionFormat,
  RenderVersionResponse,
} from '../api/types';
import { FolderPickerModal } from './FolderPickerModal';

export interface SaveVersionModalProps {
  open: boolean;
  assetId: number;
  assetFilename: string;
  defaultLabel?: string;
  hasUnsavedEdits?: boolean;
  onEnsureEditsSaved?: () => Promise<void>;
  onSaved?: (result: RenderVersionResponse) => void;
  onClose: () => void;
}

const FORMAT_OPTIONS: Array<{
  id: RenderVersionFormat;
  label: string;
  sublabel: string;
  ext: string;
}> = [
  { id: 'jpeg', label: 'JPEG', sublabel: '95% · Full EXIF', ext: 'jpg' },
  { id: 'png', label: 'PNG', sublabel: 'Lossless', ext: 'png' },
  { id: 'webp', label: 'WebP', sublabel: '95%', ext: 'webp' },
];

const REPLACEABLE_EXT_FORMAT: Record<string, RenderVersionFormat> = {
  jpg: 'jpeg',
  jpeg: 'jpeg',
  png: 'png',
  webp: 'webp',
};

function getOriginalReplaceableFormat(filename: string): RenderVersionFormat | null {
  const dotIdx = filename.lastIndexOf('.');
  if (dotIdx < 0 || dotIdx === filename.length - 1) return null;
  const ext = filename.slice(dotIdx + 1).toLowerCase();
  return REPLACEABLE_EXT_FORMAT[ext] ?? null;
}

function stripExtension(filename: string): string {
  const dotIdx = filename.lastIndexOf('.');
  return dotIdx > 0 ? filename.slice(0, dotIdx) : filename;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function SaveVersionModal({
  open,
  assetId,
  assetFilename,
  defaultLabel = 'Edited Version',
  hasUnsavedEdits = false,
  onEnsureEditsSaved,
  onSaved,
  onClose,
}: SaveVersionModalProps) {
  const [label, setLabel] = useState(defaultLabel || 'Edited Version');
  const [destination, setDestination] = useState<RenderVersionDestination>('alongside_original');
  const [format, setFormat] = useState<RenderVersionFormat>('jpeg');
  const [exportDir, setExportDir] = useState('');
  const [appendExif, setAppendExif] = useState(true);
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [saving, setSaving] = useState(false);
  const [pickingFolder, setPickingFolder] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [result, setResult] = useState<RenderVersionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setLabel(defaultLabel?.trim() || 'Edited Version');
    setDestination('alongside_original');
    setFormat('jpeg');
    setAppendExif(true);
    setConfirmReplace(false);
    setResult(null);
    setError(null);
  }, [open, assetId, defaultLabel]);

  if (!open) return null;

  const originalReplaceFormat = getOriginalReplaceableFormat(assetFilename || '');
  const canReplaceOriginal = originalReplaceFormat !== null;
  const isReplaceOriginal = destination === 'replace_original';
  const effectiveFormat: RenderVersionFormat =
    isReplaceOriginal && originalReplaceFormat ? originalReplaceFormat : format;

  const formatMeta =
    FORMAT_OPTIONS.find((f) => f.id === effectiveFormat) ?? FORMAT_OPTIONS[0]!;
  const stem = stripExtension(assetFilename || 'photo');
  const siblingPreviewName = `${stem}_Mirrormere.${formatMeta.ext}`;
  const customDirMissing = destination === 'custom_folder' && !exportDir.trim();
  const replaceNeedsConfirm = isReplaceOriginal && (!canReplaceOriginal || !confirmReplace);

  const handleSelectDestination = (next: RenderVersionDestination) => {
    setDestination(next);
    setResult(null);
    if (next === 'replace_original' && originalReplaceFormat) {
      setFormat(originalReplaceFormat);
    }
    if (next !== 'replace_original') {
      setConfirmReplace(false);
    }
  };

  const handleBrowseFolder = async () => {
    setPickingFolder(true);
    try {
      const res = await apiClient.pickDirectory({
        title: 'Choose Folder for Edited Copy',
        initial_path: exportDir.trim() || undefined,
      });
      if (res.status === 'selected' && res.path) {
        setExportDir(res.path);
      } else if (res.status === 'unavailable') {
        setFolderPickerOpen(true);
      }
    } catch {
      setFolderPickerOpen(true);
    } finally {
      setPickingFolder(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving || customDirMissing || replaceNeedsConfirm) return;
    setSaving(true);
    setError(null);
    try {
      if (hasUnsavedEdits && onEnsureEditsSaved) {
        await onEnsureEditsSaved();
      }
      const res = await apiClient.renderAssetVersion(assetId, {
        destination,
        format: effectiveFormat,
        quality: effectiveFormat === 'png' ? undefined : 95,
        label: label.trim() || 'Edited Version',
        export_dir: destination === 'custom_folder' ? exportDir.trim() : undefined,
        append_mirrormere_exif: appendExif,
        ...(isReplaceOriginal ? { confirm_replace_original: true } : {}),
      });
      setResult(res);
      onSaved?.(res);
    } catch (err) {
      setError(`Could not save edited version: ${String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
        role="dialog"
        aria-modal="true"
        aria-label="Save New Version"
        data-testid="save-version-modal"
        onClick={onClose}
      >
        <form
          onSubmit={(e) => void handleSubmit(e)}
          onClick={(e) => e.stopPropagation()}
          className="w-full max-w-xl max-h-[90vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
        >
          {/* Header */}
          <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 min-w-0">
              <ImageDown className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
              <div className="min-w-0">
                <h2 className="text-sm font-semibold truncate">Save New Version</h2>
                <p className="text-[11px] text-[var(--mm-fg-muted)] truncate">{assetFilename}</p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Save New Version modal"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] shrink-0"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Body */}
          <div className="p-4 space-y-4 overflow-y-auto">
            {/* Dynamic Top Notice Banner */}
            {isReplaceOriginal ? (
              <div
                data-testid="save-version-replace-warning"
                className="flex items-start gap-2 px-3 py-2 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span className="leading-snug">
                  Replaces{' '}
                  <code className="font-mono-tabular font-semibold">{assetFilename}</code> on disk
                  (a lossless safety backup of the original is saved inside Mirrormere).
                </span>
              </div>
            ) : (
              <div
                data-testid="save-version-reassurance"
                className="flex items-start gap-2 px-3 py-2 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius"
              >
                <ShieldCheck className="w-4 h-4 shrink-0 mt-0.5" />
                <span className="leading-snug">
                  Your original photo is never overwritten—Mirrormere creates a new edited version
                  while keeping the original intact.
                </span>
              </div>
            )}

            {/* Version Name */}
            <label className="block space-y-1">
              <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                Version Name
              </span>
              <input
                type="text"
                aria-label="Version Name"
                data-testid="save-version-label-input"
                value={label}
                disabled={saving}
                onChange={(e) => {
                  setLabel(e.target.value);
                  if (result) setResult(null);
                }}
                placeholder="Edited Version"
                className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius"
              />
            </label>

            {/* Where to Save Radio Cards */}
            <div className="space-y-1.5" role="radiogroup" aria-label="Where to Save">
              <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                Where to Save
              </span>

              {/* 1. Alongside Original (Default) */}
              <label
                data-testid="save-dest-alongside_original"
                className={`flex items-start gap-2.5 p-2.5 border mm-radius cursor-pointer transition-colors ${
                  destination === 'alongside_original'
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                }`}
              >
                <input
                  type="radio"
                  name="save-version-destination"
                  value="alongside_original"
                  checked={destination === 'alongside_original'}
                  disabled={saving}
                  onChange={() => handleSelectDestination('alongside_original')}
                  className="mt-0.5 accent-[var(--mm-accent)]"
                />
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-[var(--mm-fg)]">
                      Create new file next to original
                    </span>
                    <span className="px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]">
                      Default
                    </span>
                  </div>
                  <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                    Creates{' '}
                    <code className="font-mono-tabular text-[var(--mm-fg)]">
                      {siblingPreviewName}
                    </code>{' '}
                    beside the original; original is never modified.
                  </p>
                </div>
              </label>

              {/* 2. Managed Variant */}
              <label
                data-testid="save-dest-managed_variant"
                className={`flex items-start gap-2.5 p-2.5 border mm-radius cursor-pointer transition-colors ${
                  destination === 'managed_variant'
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                }`}
              >
                <input
                  type="radio"
                  name="save-version-destination"
                  value="managed_variant"
                  checked={destination === 'managed_variant'}
                  disabled={saving}
                  onChange={() => handleSelectDestination('managed_variant')}
                  className="mt-0.5 accent-[var(--mm-accent)]"
                />
                <div className="min-w-0 flex-1 space-y-0.5">
                  <span className="font-medium text-[var(--mm-fg)] block">
                    Save inside Mirrormere (Linked Version)
                  </span>
                  <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                    Keeps your original photo folder untouched; compare Before/After with{' '}
                    <kbd className="px-1 py-0.5 text-[10px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg)] rounded">
                      \
                    </kbd>{' '}
                    and download anytime.
                  </p>
                </div>
              </label>

              {/* 3. Custom Folder */}
              <label
                data-testid="save-dest-custom_folder"
                className={`flex items-start gap-2.5 p-2.5 border mm-radius cursor-pointer transition-colors ${
                  destination === 'custom_folder'
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                }`}
              >
                <input
                  type="radio"
                  name="save-version-destination"
                  value="custom_folder"
                  checked={destination === 'custom_folder'}
                  disabled={saving}
                  onChange={() => handleSelectDestination('custom_folder')}
                  className="mt-0.5 accent-[var(--mm-accent)]"
                />
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div>
                    <span className="font-medium text-[var(--mm-fg)] block">
                      Save copy to another folder…
                    </span>
                    <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                      Pick any export folder on this computer without touching your library folder.
                    </p>
                  </div>

                  {destination === 'custom_folder' && (
                    <div
                      className="flex gap-1.5 pt-1"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="text"
                        aria-label="Export folder"
                        data-testid="save-version-export-dir-input"
                        spellCheck={false}
                        value={exportDir}
                        disabled={saving}
                        onChange={(e) => setExportDir(e.target.value)}
                        placeholder="Choose destination folder…"
                        className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                      />
                      <button
                        type="button"
                        disabled={pickingFolder || saving}
                        onClick={() => void handleBrowseFolder()}
                        data-testid="save-version-browse-btn"
                        className="inline-flex items-center gap-1.5 h-8 px-2.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-50 mm-radius shrink-0"
                      >
                        <FolderOpen className="w-3.5 h-3.5" />
                        <span>{pickingFolder ? 'Picking…' : 'Browse…'}</span>
                      </button>
                    </div>
                  )}
                </div>
              </label>

              {/* 4. Replace Original File */}
              <label
                data-testid="save-dest-replace_original"
                className={`flex items-start gap-2.5 p-2.5 border mm-radius transition-colors ${
                  !canReplaceOriginal
                    ? 'border-[var(--mm-border)] bg-[var(--mm-bg)]/35 opacity-60 cursor-not-allowed'
                    : isReplaceOriginal
                      ? 'border-[var(--mm-warning)]/80 bg-[var(--mm-warning)]/12 cursor-pointer'
                      : 'border-[var(--mm-warning)]/35 bg-[var(--mm-warning)]/5 hover:border-[var(--mm-warning)]/65 cursor-pointer'
                }`}
              >
                <input
                  type="radio"
                  name="save-version-destination"
                  value="replace_original"
                  checked={isReplaceOriginal}
                  disabled={saving || !canReplaceOriginal}
                  onChange={() => handleSelectDestination('replace_original')}
                  className="mt-0.5 accent-[var(--mm-warning)]"
                />
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-[var(--mm-fg)]">
                      Replace original file
                    </span>
                    <span className="px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider rounded bg-[var(--mm-warning)]/20 text-[var(--mm-warning)]">
                      Overwrites Disk
                    </span>
                  </div>
                  {canReplaceOriginal ? (
                    <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                      Atomically replaces{' '}
                      <code className="font-mono-tabular text-[var(--mm-fg)]">
                        {assetFilename}
                      </code>{' '}
                      in-place after saving a lossless safety backup inside Mirrormere.
                    </p>
                  ) : (
                    <p
                      data-testid="save-dest-replace-disabled-reason"
                      className="text-[11px] text-[var(--mm-warning)] leading-snug"
                    >
                      RAW/HEIC originals cannot be replaced in-place — use Create new file next to
                      original.
                    </p>
                  )}

                  {isReplaceOriginal && canReplaceOriginal && (
                    <label
                      className="flex items-start gap-2 pt-1.5 mt-1 border-t border-[var(--mm-warning)]/30 cursor-pointer"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="checkbox"
                        checked={confirmReplace}
                        disabled={saving}
                        data-testid="save-version-confirm-replace-checkbox"
                        aria-label={`I confirm I want to replace ${assetFilename} on disk`}
                        onChange={(e) => setConfirmReplace(e.target.checked)}
                        className="mt-0.5 accent-[var(--mm-warning)]"
                      />
                      <span className="text-[11px] font-medium text-[var(--mm-warning)] leading-snug">
                        I confirm I want to replace{' '}
                        <code className="font-mono-tabular">{assetFilename}</code> on disk
                      </span>
                    </label>
                  )}
                </div>
              </label>
            </div>

            {/* Format Picker */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                  Format
                </span>
                {isReplaceOriginal && (
                  <span
                    data-testid="save-version-format-locked-note"
                    className="text-[10px] text-[var(--mm-warning)] font-medium"
                  >
                    Matches original format ({formatMeta.label})
                  </span>
                )}
              </div>
              <div
                role="radiogroup"
                aria-label="Output Format"
                className="grid grid-cols-3 gap-1.5"
              >
                {FORMAT_OPTIONS.map((opt) => {
                  const selected = effectiveFormat === opt.id;
                  const lockedOut = isReplaceOriginal && !selected;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      disabled={saving || lockedOut}
                      data-testid={`save-version-format-${opt.id}`}
                      onClick={() => {
                        if (isReplaceOriginal) return;
                        setFormat(opt.id);
                        setResult(null);
                      }}
                      className={`p-2 text-left border mm-radius transition-colors ${
                        selected
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                      } ${lockedOut ? 'opacity-40 cursor-not-allowed' : ''}`}
                    >
                      <div className="font-semibold text-xs text-[var(--mm-fg)]">{opt.label}</div>
                      <div className="text-[10px] text-[var(--mm-fg-muted)]">{opt.sublabel}</div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* EXIF Metadata Checkbox */}
            <label className="flex items-start gap-2 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
              <input
                type="checkbox"
                checked={appendExif}
                disabled={saving}
                data-testid="save-version-exif-checkbox"
                aria-label="Preserve original EXIF and append Mirrormere to Software tag"
                onChange={(e) => setAppendExif(e.target.checked)}
                className="mt-0.5 accent-[var(--mm-accent)]"
              />
              <span className="text-[11px] leading-snug text-[var(--mm-fg)]">
                Preserve original EXIF and append Mirrormere to Software tag (e.g.{' '}
                <code className="font-mono-tabular text-[var(--mm-accent)]">
                  DxO PhotoLab; Mirrormere
                </code>
                )
              </span>
            </label>

            {error && (
              <div
                data-testid="save-version-error"
                className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
              >
                {error}
              </div>
            )}

            {result && (
              <div
                data-testid="save-version-success"
                className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius space-y-2"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-1.5 font-semibold min-w-0">
                    <CheckCircle2 className="w-4 h-4 shrink-0" />
                    <span className="truncate">
                      {result.destination === 'replace_original' ? 'Replaced' : 'Saved'}{' '}
                      {result.filename}
                    </span>
                  </div>
                  <a
                    href={apiClient.getVariantDownloadUrl(result.variant.id)}
                    download={result.filename}
                    data-testid="save-version-download-link"
                    className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 rounded shrink-0"
                  >
                    <Download className="w-3 h-3" />
                    <span>Download Copy</span>
                  </a>
                </div>
                <div className="text-[11px] text-[var(--mm-fg)] space-y-0.5">
                  <div className="font-mono-tabular">
                    {result.width} × {result.height} · {result.format.toUpperCase()} ·{' '}
                    {formatBytes(result.byte_size)}
                  </div>
                  {result.saved_path && (
                    <div
                      className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate"
                      title={result.saved_path}
                    >
                      {result.saved_path}
                    </div>
                  )}
                  {result.backup_path && (
                    <div
                      data-testid="save-version-backup-path"
                      className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate"
                      title={result.backup_path}
                    >
                      Safety backup: {result.backup_path}
                    </div>
                  )}
                  {result.software_tag && (
                    <div
                      data-testid="save-version-software-tag"
                      className="font-mono-tabular text-[11px] text-[var(--mm-accent)]"
                    >
                      EXIF Software: {result.software_tag}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Footer */}
          <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex items-center justify-between gap-2 shrink-0">
            <span className="text-[11px] text-[var(--mm-fg-muted)]">
              {hasUnsavedEdits
                ? 'Unsaved slider changes will be saved automatically.'
                : 'Renders full-resolution image from your active edit stack.'}
            </span>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={onClose}
                className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                {result ? 'Done' : 'Cancel'}
              </button>
              <button
                type="submit"
                disabled={saving || customDirMissing || replaceNeedsConfirm}
                data-testid="save-version-submit-btn"
                className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 font-medium text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius ${
                  isReplaceOriginal ? 'bg-[var(--mm-warning)]' : 'bg-[var(--mm-accent)]'
                }`}
              >
                {isReplaceOriginal ? (
                  <AlertTriangle className="w-3.5 h-3.5" />
                ) : (
                  <ImageDown className="w-3.5 h-3.5" />
                )}
                <span>
                  {isReplaceOriginal
                    ? saving
                      ? 'Replacing Original…'
                      : 'Replace Original File'
                    : saving
                      ? 'Saving Version…'
                      : 'Approve & Save New File'}
                </span>
              </button>
            </div>
          </div>
        </form>
      </div>

      <FolderPickerModal
        open={folderPickerOpen}
        title="Choose Folder for Edited Copy"
        initialPath={exportDir.trim() || undefined}
        selectLabel="Select Folder"
        onSelect={(selectedPath) => {
          setExportDir(selectedPath);
          setFolderPickerOpen(false);
        }}
        onClose={() => setFolderPickerOpen(false)}
      />
    </>
  );
}
