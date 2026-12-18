import { useState } from 'react';
import { AlertTriangle, CheckCircle2, FileCode2, FolderOpen, ShieldCheck, X } from 'lucide-react';
import { apiClient } from '../api/client';
import type { XmpExportMode, XmpExportResult, XmpNamingStyle } from '../api/types';
import { FolderPickerModal } from './FolderPickerModal';

interface XmpExportModalProps {
  open: boolean;
  assetIds: number[];
  allowInPlaceXmp?: boolean;
  onClose: () => void;
}

export function XmpExportModal({
  open,
  assetIds,
  allowInPlaceXmp = false,
  onClose,
}: XmpExportModalProps) {
  const [mode, setMode] = useState<XmpExportMode>('export_bundle');
  const [namingStyle, setNamingStyle] = useState<XmpNamingStyle>('standard_stem');
  const [outputDir, setOutputDir] = useState('');
  const [confirmInPlace, setConfirmInPlace] = useState(false);
  const [overwriteForeign, setOverwriteForeign] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [pickingFolder, setPickingFolder] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [result, setResult] = useState<XmpExportResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const inPlaceBlocked = mode === 'in_place' && (!allowInPlaceXmp || !confirmInPlace);

  const handleBrowseOutputDir = async () => {
    setPickingFolder(true);
    try {
      const res = await apiClient.pickDirectory({
        title: 'Choose XMP Export Directory',
        initial_path: outputDir.trim() || undefined,
      });
      if (res.status === 'selected' && res.path) {
        setOutputDir(res.path);
      } else if (res.status === 'unavailable') {
        setFolderPickerOpen(true);
      }
    } catch {
      setFolderPickerOpen(true);
    } finally {
      setPickingFolder(false);
    }
  };

  const handleExport = async (e: React.FormEvent) => {
    e.preventDefault();
    if (inPlaceBlocked) return;
    setExporting(true);
    setError(null);
    try {
      const res = await apiClient.exportXmp({
        asset_ids: assetIds,
        mode,
        output_dir: outputDir.trim() || undefined,
        naming_style: namingStyle,
        confirm_in_place: mode === 'in_place' ? confirmInPlace : false,
        overwrite_foreign: overwriteForeign,
      });
      setResult(res);
    } catch (err) {
      setError(`Export failed: ${String(err)}`);
    } finally {
      setExporting(false);
    }
  };

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
        role="dialog"
        aria-modal="true"
        aria-label="Export XMP Sidecars"
        data-testid="xmp-export-modal"
        onClick={onClose}
      >
      <form
        onSubmit={(e) => void handleExport(e)}
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-lg border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
      >
        <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FileCode2 className="w-4 h-4 text-[var(--mm-accent)]" />
            <h2 className="text-sm font-semibold">Export XMP Sidecars ({assetIds.length})</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close XMP export modal"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-4">
          {mode === 'export_bundle' && (
            <div className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius">
              <ShieldCheck className="w-4 h-4 shrink-0" />
              <span>~/photos stays 100% untouched — exports to a separate bundle directory.</span>
            </div>
          )}

          {/* Mode Selection */}
          <div className="space-y-1.5">
            <label className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
              Export Mode
            </label>
            <select
              aria-label="XMP Export Mode"
              value={mode}
              onChange={(e) => {
                setMode(e.target.value as XmpExportMode);
                setConfirmInPlace(false);
                setResult(null);
              }}
              className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              <option value="export_bundle">
                Mode A: export_bundle (Default — hardlinked originals + XMPs)
              </option>
              <option value="sidecar_tree">
                Mode B: sidecar_tree (Mirrored XMP folder only)
              </option>
              <option value="in_place" disabled={!allowInPlaceXmp}>
                Mode C: in_place (Opt-in only{!allowInPlaceXmp ? ' — locked in Library Settings' : ''})
              </option>
            </select>
          </div>

          {mode === 'in_place' && (
            <div className="p-3 border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius space-y-2">
              <div className="flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>
                  Writes .xmp sidecars next to originals. Originals remain untouched and foreign
                  .xmp files are skipped unless overwrite is explicitly checked.
                </span>
              </div>
              <label className="flex items-center gap-2 cursor-pointer text-[var(--mm-fg)]">
                <input
                  type="checkbox"
                  checked={confirmInPlace}
                  onChange={(e) => setConfirmInPlace(e.target.checked)}
                  className="accent-[var(--mm-warning)]"
                />
                <span>I explicitly confirm writing in-place .xmp sidecars</span>
              </label>
            </div>
          )}

          {/* Naming Convention */}
          <div className="space-y-1.5">
            <label className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
              Editor Naming Convention
            </label>
            <select
              aria-label="XMP Naming Style"
              value={namingStyle}
              onChange={(e) => setNamingStyle(e.target.value as XmpNamingStyle)}
              className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              <option value="standard_stem">
                Lightroom / DxO / Darktable Import (&lt;stem&gt;.xmp)
              </option>
              <option value="darktable_ext">
                Darktable Native Metadata (&lt;stem&gt;.&lt;ext&gt;.xmp)
              </option>
            </select>
          </div>

          {mode !== 'in_place' && (
            <div className="space-y-1">
              <label
                htmlFor="xmp-output-dir"
                className="text-[10px] uppercase text-[var(--mm-fg-muted)] block"
              >
                Output Directory (optional — defaults to Mirrormere export dir)
              </label>
              <div className="flex gap-1.5">
                <input
                  id="xmp-output-dir"
                  type="text"
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  placeholder="Choose a folder or leave blank for default…"
                  aria-label="XMP output directory"
                  className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
                <button
                  type="button"
                  disabled={pickingFolder}
                  onClick={() => void handleBrowseOutputDir()}
                  data-testid="xmp-browse-button"
                  className="inline-flex items-center gap-1.5 h-8 px-2.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-50 mm-radius shrink-0"
                >
                  <FolderOpen className="w-3.5 h-3.5" />
                  <span>{pickingFolder ? 'Picking…' : 'Browse...'}</span>
                </button>
              </div>
            </div>
          )}

          <label className="flex items-center gap-2 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer">
            <input
              type="checkbox"
              checked={overwriteForeign}
              onChange={(e) => setOverwriteForeign(e.target.checked)}
              className="accent-[var(--mm-accent)]"
            />
            <span>Overwrite pre-existing foreign .xmp sidecars (off by default)</span>
          </label>

          {error && (
            <div className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
              {error}
            </div>
          )}

          {result && (
            <div
              data-testid="xmp-export-success"
              className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius space-y-1"
            >
              <div className="flex items-center gap-1.5 font-medium">
                <CheckCircle2 className="w-4 h-4" />
                <span>Exported {result.exported_count} XMP sidecar(s)</span>
              </div>
              {result.output_dir && (
                <div className="font-mono-tabular text-[11px] truncate">{result.output_dir}</div>
              )}
            </div>
          )}
        </div>

        <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
          >
            Close
          </button>
          <button
            type="submit"
            disabled={exporting || inPlaceBlocked}
            className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
          >
            {exporting ? 'Exporting…' : 'Export XMP'}
          </button>
        </div>
      </form>
    </div>

    <FolderPickerModal
      open={folderPickerOpen}
      title="Choose XMP Export Directory"
      initialPath={outputDir.trim() || undefined}
      selectLabel="Select Folder"
      onSelect={(selectedPath) => {
        setOutputDir(selectedPath);
        setFolderPickerOpen(false);
      }}
      onClose={() => setFolderPickerOpen(false)}
    />
    </>
  );
}
