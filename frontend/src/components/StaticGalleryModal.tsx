import { useEffect, useState } from 'react';
import {
  CheckCircle2,
  FolderOpen,
  Globe,
  Lock,
  ShieldCheck,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type { CollectionOut, StaticGalleryExportResponse } from '../api/types';
import { FolderPickerModal } from './FolderPickerModal';

interface StaticGalleryModalProps {
  open: boolean;
  collection: CollectionOut | null;
  onClose: () => void;
}

function formatTotalBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function StaticGalleryModal({ open, collection, onClose }: StaticGalleryModalProps) {
  const [title, setTitle] = useState('');
  const [subtitle, setSubtitle] = useState('');
  const [outputDir, setOutputDir] = useState('');
  const [password, setPassword] = useState('');
  const [maxLongEdge, setMaxLongEdge] = useState<number>(2048);
  const [includeCaptions, setIncludeCaptions] = useState(true);
  const [includeDates, setIncludeDates] = useState(true);
  const [pickingFolder, setPickingFolder] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [result, setResult] = useState<StaticGalleryExportResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !collection) return;
    setTitle(collection.trip_location_label || collection.name);
    setSubtitle(collection.description ?? '');
    setOutputDir('');
    setPassword('');
    setMaxLongEdge(2048);
    setIncludeCaptions(true);
    setIncludeDates(true);
    setResult(null);
    setError(null);
  }, [open, collection]);

  if (!open || !collection) return null;

  const handleBrowseOutputDir = async () => {
    setPickingFolder(true);
    try {
      const res = await apiClient.pickDirectory({
        title: 'Choose Web Gallery Export Folder',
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
    setExporting(true);
    setError(null);
    try {
      const res = await apiClient.exportStaticGallery(collection.id, {
        title: title.trim() || undefined,
        subtitle: subtitle.trim() || undefined,
        output_dir: outputDir.trim() || undefined,
        password: password || undefined,
        max_long_edge: maxLongEdge,
        include_captions: includeCaptions,
        include_dates: includeDates,
      });
      setResult(res);
    } catch (err) {
      setError(`Could not export web gallery: ${String(err)}`);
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
        aria-label="Export Web Gallery"
        data-testid="static-gallery-modal"
        onClick={onClose}
      >
        <form
          onSubmit={(e) => void handleExport(e)}
          onClick={(e) => e.stopPropagation()}
          className="w-full max-w-lg max-h-[90vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
        >
          {/* Header */}
          <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <Globe className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
              <h2 className="text-sm font-semibold truncate">Export Web Gallery</h2>
            </div>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close Export Web Gallery modal"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          {/* Body */}
          <div className="p-4 space-y-3.5 overflow-y-auto">
            <div className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius">
              <ShieldCheck className="w-4 h-4 shrink-0" />
              <span>
                Creates a self-contained HTML photo gallery with resized copies — no cloud server
                needed and originals stay untouched.
              </span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Gallery Title
                </span>
                <input
                  type="text"
                  aria-label="Gallery Title"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Summer in Kyoto"
                  disabled={exporting}
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>

              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Subtitle (Optional)
                </span>
                <input
                  type="text"
                  aria-label="Gallery Subtitle"
                  value={subtitle}
                  onChange={(e) => setSubtitle(e.target.value)}
                  placeholder="Highlights for family"
                  disabled={exporting}
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>
            </div>

            {/* Output Folder */}
            <div className="space-y-1">
              <label
                htmlFor="static-gallery-output-dir"
                className="text-[10px] uppercase text-[var(--mm-fg-muted)] block"
              >
                Output Folder (Optional — defaults to Mirrormere exports folder)
              </label>
              <div className="flex gap-1.5">
                <input
                  id="static-gallery-output-dir"
                  type="text"
                  aria-label="Output Folder"
                  spellCheck={false}
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  placeholder="Choose a folder or leave blank for default…"
                  disabled={exporting}
                  className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
                <button
                  type="button"
                  disabled={pickingFolder || exporting}
                  onClick={() => void handleBrowseOutputDir()}
                  data-testid="gallery-browse-folder-btn"
                  className="inline-flex items-center gap-1.5 px-3 h-8 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius shrink-0"
                >
                  <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>{pickingFolder ? 'Picking…' : 'Browse…'}</span>
                </button>
              </div>
            </div>

            {/* Optional Password (Client-Side AES-GCM Encryption) */}
            <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2">
              <label className="block space-y-1">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 font-medium text-[var(--mm-fg)]">
                    <Lock className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                    <span>Password Protection (Optional)</span>
                  </span>
                  <span className="text-[10px] text-[var(--mm-fg-muted)]">
                    AES-GCM in-browser encryption
                  </span>
                </div>
                <input
                  type="password"
                  autoComplete="new-password"
                  aria-label="Gallery Password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Leave blank for an open gallery, or enter a passphrase…"
                  disabled={exporting}
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>
              <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                When a password is set, photos are encrypted with AES-GCM so visitors unlock and
                decrypt them directly in their browser — safe to host on any static web host or USB
                drive.
              </p>
            </div>

            {/* Resolution & Metadata Options */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 items-start">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Max Photo Size
                </span>
                <select
                  aria-label="Max Photo Size"
                  value={maxLongEdge}
                  onChange={(e) => setMaxLongEdge(Number(e.target.value))}
                  disabled={exporting}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius font-mono-tabular"
                >
                  <option value={1600}>1600px (Compact)</option>
                  <option value={2048}>2048px (Balanced — Default)</option>
                  <option value={3200}>3200px (High Resolution)</option>
                </select>
              </label>

              <div className="space-y-1.5 pt-1 sm:pt-4">
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    aria-label="Include Captions"
                    checked={includeCaptions}
                    disabled={exporting}
                    onChange={(e) => setIncludeCaptions(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Include Captions</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    aria-label="Include Dates"
                    checked={includeDates}
                    disabled={exporting}
                    onChange={(e) => setIncludeDates(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Include Capture Dates</span>
                </label>
              </div>
            </div>

            {error && (
              <div className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
                {error}
              </div>
            )}

            {result && (
              <div
                data-testid="static-gallery-success"
                className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <CheckCircle2 className="w-4 h-4 shrink-0" />
                    <span>
                      Exported {result.asset_count} photo{result.asset_count === 1 ? '' : 's'} (
                      {formatTotalBytes(result.total_bytes)})
                    </span>
                  </div>
                  {result.encrypted && (
                    <span
                      data-testid="static-gallery-encrypted-badge"
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium rounded-full border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]"
                    >
                      <Lock className="w-3 h-3" />
                      <span>AES-GCM Encrypted</span>
                    </span>
                  )}
                </div>
                <div className="font-mono-tabular text-[11px] text-[var(--mm-fg)] break-all">
                  Folder: {result.output_dir}
                </div>
                <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] break-all">
                  Open: {result.index_html_path}
                </div>
              </div>
            )}
          </div>

          {/* Footer */}
          <div className="shrink-0 px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              {result ? 'Done' : 'Cancel'}
            </button>
            <button
              type="submit"
              disabled={exporting}
              data-testid="static-gallery-submit-btn"
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>{exporting ? 'Exporting…' : 'Export Web Gallery'}</span>
            </button>
          </div>
        </form>
      </div>

      <FolderPickerModal
        open={folderPickerOpen}
        title="Choose Web Gallery Export Folder"
        initialPath={outputDir.trim() || undefined}
        selectLabel="Select Export Folder"
        onSelect={(path) => {
          setOutputDir(path);
          setFolderPickerOpen(false);
        }}
        onClose={() => setFolderPickerOpen(false)}
      />
    </>
  );
}
