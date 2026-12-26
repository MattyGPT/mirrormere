import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Calendar,
  Check,
  HardDrive,
  Loader2,
  Sparkles,
  X,
} from 'lucide-react';
import {
  type DateSuggestion,
  getDateSuggestions,
  type RawExifMode,
  updateAssetsCaptureDate,
  type UpdateCaptureDateResponse,
} from '../api/geo';
import type { AssetSummary } from '../api/types';

const RAW_EXT_REGEX = /\.(arw|cr2|cr3|nef|nrw|dng|raf|orf|rw2|pef|srw|sr2|srf|iiq|3fr|x3f)$/i;

export interface EditDateModalProps {
  open: boolean;
  assets: AssetSummary[];
  onClose: () => void;
  onUpdated: (result: UpdateCaptureDateResponse) => void;
}

function splitIsoToDateTime(iso: string | null | undefined): { date: string; time: string } {
  if (!iso) return { date: '', time: '12:00:00' };
  const cleaned = iso.replace(' ', 'T');
  const datePart = cleaned.slice(0, 10);
  const timePart = cleaned.length >= 19 ? cleaned.slice(11, 19) : '12:00:00';
  return {
    date: /^\d{4}-\d{2}-\d{2}$/.test(datePart) ? datePart : '',
    time: /^\d{2}:\d{2}(:\d{2})?$/.test(timePart)
      ? timePart.length === 5
        ? `${timePart}:00`
        : timePart
      : '12:00:00',
  };
}

export function EditDateModal({ open, assets, onClose, onUpdated }: EditDateModalProps) {
  const assetIds = useMemo(() => assets.map((a) => a.id), [assets]);
  const hasRawFiles = useMemo(
    () => assets.some((a) => RAW_EXT_REGEX.test(a.filename || a.rel_path || '')),
    [assets],
  );

  const [dateStr, setDateStr] = useState('');
  const [timeStr, setTimeStr] = useState('12:00:00');
  const [writeExif, setWriteExif] = useState(true);
  const [rawMode, setRawMode] = useState<RawExifMode>('sidecar_xmp');
  const [syncFileMtime, setSyncFileMtime] = useState(true);
  const [suggestions, setSuggestions] = useState<DateSuggestion[]>([]);
  const [loadingSug, setLoadingSug] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const init = splitIsoToDateTime(assets[0]?.captured_at);
    setDateStr(init.date);
    setTimeStr(init.time);
    setError(null);
    setSuggestions([]);
    if (assetIds.length === 0) return;
    let cancelled = false;
    setLoadingSug(true);
    getDateSuggestions(assetIds.slice(0, 50))
      .then((res) => {
        if (!cancelled) setSuggestions(res.suggestions ?? []);
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoadingSug(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, assetIds.join(',')]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (!saving) onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, saving, onClose]);

  if (!open) return null;

  const handleApplySuggestion = (sug: DateSuggestion) => {
    const parsed = splitIsoToDateTime(sug.captured_at);
    if (parsed.date) setDateStr(parsed.date);
    if (parsed.time) setTimeStr(parsed.time);
  };

  const handleSave = async () => {
    if (!dateStr || saving) return;
    const normalizedTime =
      timeStr.length === 5 ? `${timeStr}:00` : timeStr || '12:00:00';
    const iso = `${dateStr}T${normalizedTime}Z`;
    setSaving(true);
    setError(null);
    try {
      const res = await updateAssetsCaptureDate({
        asset_ids: assetIds,
        captured_at: iso,
        write_exif: writeExif,
        raw_mode: rawMode,
        sync_file_mtime: syncFileMtime,
        background: writeExif,
      });
      if (res.updated_count === 0 && res.failed_count > 0) {
        setError(res.results.find((r) => r.error)?.error || 'Failed to update capture date.');
        return;
      }
      onUpdated(res);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="edit-date-modal-title"
      data-testid="edit-date-modal"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      onClick={() => {
        if (!saving) onClose();
      }}
    >
      <div
        className="w-full max-w-md border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Calendar className="w-4 h-4 text-[var(--mm-accent)]" />
            <h2 id="edit-date-modal-title" className="text-sm font-semibold">
              Edit Capture Date
            </h2>
            <span className="px-2 py-0.5 text-[11px] font-mono-tabular rounded-full bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] border border-[var(--mm-accent)]/35">
              {assets.length} {assets.length === 1 ? 'photo' : 'photos'}
            </span>
          </div>
          <button
            type="button"
            aria-label="Close edit date dialog"
            disabled={saving}
            onClick={onClose}
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-40"
          >
            <X className="w-4 h-4" />
          </button>
        </header>

        <div className="p-4 space-y-3.5 text-xs">
          {/* Preview strip */}
          <div className="flex items-center gap-1.5 overflow-x-auto">
            {assets.slice(0, 6).map((a) => (
              <img
                key={a.id}
                src={a.micro_url ?? undefined}
                alt={a.filename}
                title={a.filename}
                className="w-11 h-11 rounded object-cover border border-[var(--mm-border)] shrink-0 bg-black/30"
              />
            ))}
            {assets.length > 6 && (
              <div className="w-11 h-11 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] shrink-0">
                +{assets.length - 6}
              </div>
            )}
          </div>

          {/* Smart Folder Sibling Date Suggestions */}
          {loadingSug ? (
            <div className="flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
              <Loader2 className="w-3 h-3 animate-spin text-[var(--mm-accent)]" />
              <span>Checking sibling dates in this folder…</span>
            </div>
          ) : (
            suggestions.length > 0 && (
              <div className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 mm-radius space-y-1.5">
                <div className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                  <Sparkles className="w-3 h-3" />
                  <span>Suggested Date from Folder</span>
                </div>
                <div className="space-y-1">
                  {suggestions.map((sug, idx) => (
                    <button
                      key={`${sug.captured_at}-${idx}`}
                      type="button"
                      data-testid={`edit-date-suggestion-${idx}`}
                      onClick={() => handleApplySuggestion(sug)}
                      className="w-full px-2.5 py-1.5 text-left text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius flex items-center justify-between gap-2 transition-colors"
                    >
                      <span className="truncate text-[var(--mm-fg)]">{sug.label}</span>
                      <span className="shrink-0 text-[10px] font-semibold text-[var(--mm-accent)]">
                        Use Date
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )
          )}

          {/* Date & Time Inputs */}
          <div className="grid grid-cols-2 gap-2.5">
            <label className="block space-y-1">
              <span className="text-[11px] text-[var(--mm-fg-muted)]">Date (YYYY-MM-DD)</span>
              <input
                type="date"
                data-testid="edit-date-input"
                value={dateStr}
                onChange={(e) => setDateStr(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[var(--mm-fg)]"
              />
            </label>
            <label className="block space-y-1">
              <span className="text-[11px] text-[var(--mm-fg-muted)]">Time (UTC)</span>
              <input
                type="time"
                step="1"
                data-testid="edit-time-input"
                value={timeStr}
                onChange={(e) => setTimeStr(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[var(--mm-fg)]"
              />
            </label>
          </div>

          {/* EXIF & File Timestamp Options */}
          <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius space-y-2">
            <div className="inline-flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              <HardDrive className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>File Metadata</span>
            </div>
            <label className="flex items-start gap-2 cursor-pointer select-none text-[11px]">
              <input
                type="checkbox"
                data-testid="edit-date-write-exif"
                checked={writeExif}
                onChange={(e) => setWriteExif(e.target.checked)}
                className="mt-0.5 accent-[var(--mm-accent)]"
              />
              <span>Write EXIF DateTimeOriginal &amp; CreateDate to file</span>
            </label>
            <label className="flex items-start gap-2 cursor-pointer select-none text-[11px]">
              <input
                type="checkbox"
                checked={syncFileMtime}
                onChange={(e) => setSyncFileMtime(e.target.checked)}
                className="mt-0.5 accent-[var(--mm-accent)]"
              />
              <span>Also update file modified date on disk</span>
            </label>
            {writeExif && hasRawFiles && (
              <div className="pl-5 pt-0.5 flex flex-wrap gap-2 text-[11px]">
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input
                    type="radio"
                    name="edit-date-raw-mode"
                    checked={rawMode === 'sidecar_xmp'}
                    onChange={() => setRawMode('sidecar_xmp')}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>RAW: XMP sidecar</span>
                </label>
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input
                    type="radio"
                    name="edit-date-raw-mode"
                    checked={rawMode === 'in_place'}
                    onChange={() => setRawMode('in_place')}
                    className="accent-[var(--mm-warning)]"
                  />
                  <span>RAW: In-place</span>
                </label>
              </div>
            )}
          </div>

          {error && (
            <div
              role="alert"
              className="p-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[11px] text-[var(--mm-danger)] mm-radius flex items-start gap-1.5"
            >
              <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}
        </div>

        <footer className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/60 flex items-center justify-end gap-2">
          <button
            type="button"
            disabled={saving}
            onClick={onClose}
            className="px-3 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            Cancel
          </button>
          <button
            type="button"
            data-testid="edit-date-save-btn"
            disabled={!dateStr || saving}
            onClick={() => void handleSave()}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold bg-[var(--mm-accent)] text-[#0f111a] hover:opacity-90 mm-radius disabled:opacity-45"
          >
            {saving ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Updating…</span>
              </>
            ) : (
              <>
                <Check className="w-3.5 h-3.5" />
                <span>Save Date</span>
              </>
            )}
          </button>
        </footer>
      </div>
    </div>
  );
}
