import { useEffect, useState } from 'react';
import {
  Aperture,
  Calendar,
  Check,
  ClipboardCopy,
  ClipboardPaste,
  Columns2,
  Compass,
  FileCheck2,
  FileCode2,
  Flag,
  FolderPlus,
  ImageDown,
  MapPin,
  RefreshCw,
  Share2,
  SlidersHorizontal,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { studioApi } from '../api/studio';
import type {
  AssetFlag,
  AssetSummary,
  CollectionOut,
  EditPresetOut,
} from '../api/types';
import {
  readCopiedRecipeFromStorage,
  useAppStore,
} from '../stores/appStore';
import type { CloudApprovalLaunch } from './CloudApprovalModal';

export interface BatchDevelopBarProps {
  assets: AssetSummary[];
  selectedIds: Set<number>;
  totalMatchingCount?: number;
  sourceContext?: 'timeline' | 'collections' | 'folders';
  onSelectAllLoaded: () => void;
  onClearSelection: () => void;
  onBulkPatchAssets?: (
    assetIds: number[],
    patch: { rating?: number; flag?: AssetFlag },
  ) => Promise<void> | void;
  onAssetsPatched?: (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => void;
  onAssetsEdited?: (assetIds: number[]) => void;
  manualCollections?: CollectionOut[];
  onBulkAddToCollection?: (collectionId: number, assetIds: number[]) => Promise<void> | void;
  onBatchExportAssets?: (assets: AssetSummary[]) => void;
  onBulkExportXmp?: (assetIds: number[]) => void;
  onBulkRetag?: (assetIds: number[]) => Promise<void> | void;
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onShareAllMatching?: () => Promise<void> | void;
  onSetLocation?: (assets: AssetSummary[]) => void;
  onEditDate?: (assets: AssetSummary[]) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
  onDeleteAssets?: (assets: AssetSummary[]) => void;
}

export function BatchDevelopBar({
  assets,
  selectedIds,
  totalMatchingCount,
  sourceContext = 'timeline',
  onSelectAllLoaded,
  onClearSelection,
  onBulkPatchAssets,
  onAssetsPatched,
  onAssetsEdited,
  manualCollections = [],
  onBulkAddToCollection,
  onBatchExportAssets,
  onBulkExportXmp,
  onBulkRetag,
  onShareAssets,
  onShareAllMatching,
  onSetLocation,
  onEditDate,
  onOpenCloudApproval,
  onCompareAssets,
  onDeleteAssets,
}: BatchDevelopBarProps) {
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkFeedback, setBulkFeedback] = useState<string | null>(null);
  const [bulkCollectionOpen, setBulkCollectionOpen] = useState(false);
  const [fetchedCollections, setFetchedCollections] = useState<CollectionOut[] | null>(null);

  // Batch Develop studio popover state
  const [developOpen, setDevelopOpen] = useState(false);
  const [presets, setPresets] = useState<EditPresetOut[]>([]);
  const [presetsLoaded, setPresetsLoaded] = useState(false);
  const [selectedPresetId, setSelectedPresetId] = useState<number | ''>('');
  const [relExposure, setRelExposure] = useState(0);
  const [relTemp, setRelTemp] = useState(0);
  const [relSaturation, setRelSaturation] = useState(0);
  const [relVibrance, setRelVibrance] = useState(0);
  const [batchCommitConfirmOpen, setBatchCommitConfirmOpen] = useState(false);
  const [batchCommitKeepBackup, setBatchCommitKeepBackup] = useState(true);

  const copiedRecipe = useAppStore((s) => s.copiedRecipe);
  const setCopiedRecipe = useAppStore((s) => s.setCopiedRecipe);
  const syncCopiedRecipeFromStorage = useAppStore((s) => s.syncCopiedRecipeFromStorage);

  // Load presets lazily when Develop tray opens, and sync copied recipe from sessionStorage
  useEffect(() => {
    if (!developOpen) return;
    syncCopiedRecipeFromStorage();
    if (presetsLoaded) return;
    let cancelled = false;
    studioApi
      .listEditPresets()
      .then((list) => {
        if (!cancelled) {
          setPresets(Array.isArray(list) ? list : []);
          setPresetsLoaded(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPresets([]);
          setPresetsLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [developOpen, presetsLoaded, syncCopiedRecipeFromStorage]);

  // Reset feedback when selection empties
  useEffect(() => {
    if (selectedIds.size === 0) {
      setBulkCollectionOpen(false);
      setDevelopOpen(false);
      setBatchCommitConfirmOpen(false);
      setBulkFeedback(null);
    }
  }, [selectedIds.size]);

  if (selectedIds.size === 0) return null;

  const ids = Array.from(selectedIds);
  const selectedAssets = assets.filter((a) => selectedIds.has(a.id));
  const bulkCollectionsList =
    manualCollections.length > 0 ? manualCollections : (fetchedCollections ?? []);
  const effectiveCopiedRecipe = copiedRecipe ?? readCopiedRecipeFromStorage();

  const handleToggleBulkCollections = async () => {
    const nextOpen = !bulkCollectionOpen;
    setBulkCollectionOpen(nextOpen);
    if (nextOpen) setDevelopOpen(false);
    if (nextOpen && manualCollections.length === 0 && fetchedCollections === null) {
      try {
        const res = await apiClient.getCollections('manual');
        setFetchedCollections(res.items ?? []);
      } catch {
        setFetchedCollections([]);
      }
    }
  };

  const runBulkPatch = async (patch: { rating?: number; flag?: AssetFlag }, label: string) => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkPatchAssets) {
        await onBulkPatchAssets(ids, patch);
      } else {
        await apiClient.batchPatchAssets({ asset_ids: ids, ...patch });
        onAssetsPatched?.(ids, patch);
      }
      setBulkFeedback(`${label} (${ids.length})`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkAddToCollection = async (col: CollectionOut) => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkCollectionOpen(false);
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkAddToCollection) {
        await onBulkAddToCollection(col.id, ids);
      } else {
        await apiClient.addCollectionItems(col.id, ids);
      }
      setBulkFeedback(`Added ${ids.length} to "${col.name}"`);
    } catch (err) {
      setBulkFeedback(`Failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkExportXmp = async () => {
    if (ids.length === 0 || bulkBusy) return;
    if (onBulkExportXmp) {
      onBulkExportXmp(ids);
      return;
    }
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await apiClient.exportXmp({ asset_ids: ids, mode: 'export_bundle' });
      setBulkFeedback(`Exported ${res.exported_count} .xmp`);
    } catch (err) {
      setBulkFeedback(`Export failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBulkRetag = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      if (onBulkRetag) {
        await onBulkRetag(ids);
      } else {
        await Promise.all(ids.map((id) => apiClient.retagAssetVlm(id)));
      }
      setBulkFeedback(`Queued ${ids.length} for re-tag`);
    } catch (err) {
      setBulkFeedback(`Re-tag failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  // Studio Batch Develop Operations
  const runApplyHouseStyle = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchEditAssets({
        asset_ids: ids,
        mode: 'house_style',
      });
      onAssetsEdited?.(res.asset_ids.length > 0 ? res.asset_ids : ids);
      setBulkFeedback(
        `Applied ${res.preset_applied ?? 'House Style'} (${res.updated_count})`,
      );
    } catch (err) {
      setBulkFeedback(`House style failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runApplyPreset = async () => {
    if (ids.length === 0 || bulkBusy || selectedPresetId === '') return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchEditAssets({
        asset_ids: ids,
        mode: 'preset',
        preset_id: Number(selectedPresetId),
      });
      onAssetsEdited?.(res.asset_ids.length > 0 ? res.asset_ids : ids);
      setBulkFeedback(
        `Applied preset ${res.preset_applied ?? ''} (${res.updated_count})`.trim(),
      );
    } catch (err) {
      setBulkFeedback(`Preset failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const hasRelativeDelta =
    relExposure !== 0 || relTemp !== 0 || relSaturation !== 0 || relVibrance !== 0;

  const runApplyRelativeAdjustments = async () => {
    if (ids.length === 0 || bulkBusy || !hasRelativeDelta) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const adjustments: Record<string, number> = {};
      if (relExposure !== 0) adjustments.exposure_ev = relExposure;
      if (relTemp !== 0) adjustments.temp_shift = relTemp;
      if (relSaturation !== 0) adjustments.saturation = relSaturation;
      if (relVibrance !== 0) adjustments.vibrance = relVibrance;

      const res = await studioApi.batchEditAssets({
        asset_ids: ids,
        mode: 'relative',
        adjustments,
      });
      onAssetsEdited?.(res.asset_ids.length > 0 ? res.asset_ids : ids);
      setRelExposure(0);
      setRelTemp(0);
      setRelSaturation(0);
      setRelVibrance(0);
      setBulkFeedback(`Adjusted ${res.updated_count} photos`);
    } catch (err) {
      setBulkFeedback(`Adjust failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBatchAutoEnhance = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchAutoEnhance({
        asset_ids: ids,
        include_film_look: false,
        auto_optics: false,
      });
      const changed = res.asset_ids.length > 0 ? res.asset_ids : ids;
      if (res.updated_count > 0) onAssetsEdited?.(changed);
      setBulkFeedback(`Smart Auto Enhanced ${res.updated_count} of ${ids.length}`);
    } catch (err) {
      setBulkFeedback(`Auto Enhance failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBatchLensOptics = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchLensOptics({
        asset_ids: ids,
        enable: true,
        apply_recommended_sharpness: true,
      });
      const changed = res.asset_ids.length > 0 ? res.asset_ids : ids;
      if (res.updated_count > 0) onAssetsEdited?.(changed);
      setBulkFeedback(
        `Lens Optics: ${res.updated_count} updated${res.matched_profiles_count > 0 ? ` (${res.matched_profiles_count} matched)` : ''}`,
      );
    } catch (err) {
      setBulkFeedback(`Lens Optics failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBatchAutoHorizon = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchAutoHorizon({
        asset_ids: ids,
        apply: true,
      });
      const changed = res.items.filter((it) => it.applied).map((it) => it.asset_id);
      if (changed.length > 0) onAssetsEdited?.(changed);
      setBulkFeedback(`Straightened ${res.applied_count} of ${ids.length}`);
    } catch (err) {
      setBulkFeedback(`Auto-horizon failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runBatchAiDenoise = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchAiDenoise({
        asset_ids: ids,
        amount: 50,
      });
      setBulkFeedback(
        `AI Denoise: ${res.queued_count} queued${res.cached_count > 0 ? `, ${res.cached_count} cached` : ''}`,
      );
    } catch (err) {
      setBulkFeedback(`AI Denoise failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const replaceableSelectedCount = selectedAssets.filter(
    (a) => a.media_type !== 'video' && /\.(jpe?g|png|webp)$/i.test(a.filename || ''),
  ).length;

  const runBatchCommitEdits = async () => {
    if (ids.length === 0 || bulkBusy) return;
    setBatchCommitConfirmOpen(false);
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchCommitEdits({
        asset_ids: ids,
        confirm: true,
        keep_backup: batchCommitKeepBackup,
        append_mirrormere_exif: true,
        quality: 95,
      });
      if (res.committed_asset_ids.length > 0) {
        onAssetsEdited?.(res.committed_asset_ids);
      }
      setBulkFeedback(
        `Committed ${res.committed_count} to disk${res.skipped_count > 0 ? ` (${res.skipped_count} skipped)` : ''}`,
      );
    } catch (err) {
      setBulkFeedback(`Commit failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runCopySettings = async () => {
    const primaryId = ids[0];
    if (primaryId === undefined || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const edits = await apiClient.getAssetEdits(primaryId);
      const recipe = edits.active_stack?.recipe;
      if (!recipe) {
        setBulkFeedback('No active edits on first photo');
        return;
      }
      setCopiedRecipe(recipe);
      setBulkFeedback('Copied edit settings');
    } catch (err) {
      setBulkFeedback(`Copy failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runPasteSettings = async () => {
    const recipe = syncCopiedRecipeFromStorage() ?? effectiveCopiedRecipe;
    if (!recipe || ids.length === 0 || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      const res = await studioApi.batchEditAssets({
        asset_ids: ids,
        mode: 'absolute',
        recipe,
      });
      onAssetsEdited?.(res.asset_ids.length > 0 ? res.asset_ids : ids);
      setBulkFeedback(`Synced edits to ${res.updated_count} photos`);
    } catch (err) {
      setBulkFeedback(`Sync failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  const runShareAllMatching = async () => {
    if (!onShareAllMatching || bulkBusy) return;
    setBulkBusy(true);
    setBulkFeedback(null);
    try {
      await onShareAllMatching();
    } catch (err) {
      setBulkFeedback(`Share failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBulkBusy(false);
    }
  };

  return (
    <div
      role="region"
      aria-label="Bulk actions"
      data-testid="bulk-action-bar"
      className="absolute bottom-3 left-1/2 -translate-x-1/2 z-30 max-w-[96%] flex flex-wrap items-center gap-2 px-3 py-2 border border-[var(--mm-accent)]/60 bg-[var(--mm-bg-elevated)]/96 backdrop-blur-xs shadow-2xl mm-radius mm-text-xs"
    >
      <span
        data-testid="bulk-selected-count"
        className="font-mono-tabular font-semibold text-[var(--mm-accent)] whitespace-nowrap"
      >
        {selectedIds.size} selected
      </span>

      <button
        type="button"
        data-testid="bulk-select-all"
        onClick={onSelectAllLoaded}
        className="px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
      >
        Select All Loaded
      </button>

      <button
        type="button"
        data-testid="bulk-clear-selection"
        onClick={() => {
          setBulkCollectionOpen(false);
          setDevelopOpen(false);
          setBulkFeedback(null);
          onClearSelection();
        }}
        className="px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius whitespace-nowrap"
      >
        Clear
      </button>

      <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

      {/* Batch Develop Studio Tray Trigger */}
      <div className="relative">
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="batch-develop-toggle-btn"
          aria-expanded={developOpen}
          onClick={() => {
            setDevelopOpen((prev) => !prev);
            setBulkCollectionOpen(false);
          }}
          className={`inline-flex items-center gap-1 px-2.5 py-0.5 mm-text-xs font-medium border mm-radius transition-colors whitespace-nowrap disabled:opacity-50 ${
            developOpen
              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[var(--mm-accent-fg)]'
              : 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25'
          }`}
        >
          <SlidersHorizontal className="w-3 h-3" />
          <span>Develop</span>
        </button>

        {developOpen && (
          <div
            data-testid="batch-develop-popover"
            className="absolute bottom-full left-0 mb-2 w-80 sm:w-96 z-40 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius p-3 space-y-3"
          >
            <div className="flex items-center justify-between border-b border-[var(--mm-border)] pb-2">
              <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                <SlidersHorizontal className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Batch Develop ({ids.length})</span>
              </div>
              <button
                type="button"
                aria-label="Close Batch Develop"
                onClick={() => setDevelopOpen(false)}
                className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            {/* House Style & Presets */}
            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={bulkBusy}
                  data-testid="batch-house-style-btn"
                  onClick={() => void runApplyHouseStyle()}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] hover:opacity-90 mm-radius disabled:opacity-50"
                >
                  <Wand2 className="w-3.5 h-3.5" />
                  <span>Apply House Style</span>
                </button>
              </div>

              <div className="flex items-center gap-1.5">
                <select
                  aria-label="Select edit preset"
                  data-testid="batch-preset-select"
                  value={selectedPresetId}
                  onChange={(e) =>
                    setSelectedPresetId(e.target.value ? Number(e.target.value) : '')
                  }
                  className="flex-1 px-2 py-1 bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                >
                  <option value="">
                    {presets.length === 0 ? 'No saved presets yet' : 'Choose a preset…'}
                  </option>
                  {presets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                      {p.is_house_style ? ' (House Style)' : ''}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={bulkBusy || selectedPresetId === ''}
                  data-testid="batch-preset-apply-btn"
                  onClick={() => void runApplyPreset()}
                  className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
                >
                  Apply
                </button>
              </div>
            </div>

            {/* Copy / Paste / Sync Edit Settings */}
            <div className="flex items-center gap-1.5 pt-1 border-t border-[var(--mm-border)]/70">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-copy-settings-btn"
                onClick={() => void runCopySettings()}
                className="flex-1 inline-flex items-center justify-center gap-1 px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <ClipboardCopy className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Copy Settings</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy || !effectiveCopiedRecipe}
                data-testid="batch-paste-settings-btn"
                onClick={() => void runPasteSettings()}
                title={
                  effectiveCopiedRecipe
                    ? 'Sync copied edit settings to all selected photos'
                    : 'Copy settings from a photo in Loupe or Grid first'
                }
                className="flex-1 inline-flex items-center justify-center gap-1 px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <ClipboardPaste className="w-3 h-3 text-[var(--mm-accent)]" />
                <span>Paste / Sync</span>
              </button>
            </div>

            {/* Relative Quick Mass Adjustments */}
            <div className="space-y-2 pt-1 border-t border-[var(--mm-border)]/70">
              <div className="text-[var(--mm-fg-muted)] font-medium">
                Quick Relative Adjustments
              </div>

              <label className="block space-y-0.5">
                <div className="flex justify-between font-mono-tabular">
                  <span>Exposure</span>
                  <span>
                    {relExposure > 0 ? `+${relExposure.toFixed(1)}` : relExposure.toFixed(1)} EV
                  </span>
                </div>
                <input
                  type="range"
                  min={-2}
                  max={2}
                  step={0.1}
                  aria-label="Relative exposure EV"
                  data-testid="batch-slider-exposure"
                  value={relExposure}
                  onChange={(e) => setRelExposure(Number(e.target.value))}
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="block space-y-0.5">
                <div className="flex justify-between font-mono-tabular">
                  <span>WB Temp</span>
                  <span>{relTemp > 0 ? `+${relTemp}` : relTemp}</span>
                </div>
                <input
                  type="range"
                  min={-50}
                  max={50}
                  step={1}
                  aria-label="Relative white balance temperature"
                  data-testid="batch-slider-temp"
                  value={relTemp}
                  onChange={(e) => setRelTemp(Number(e.target.value))}
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="block space-y-0.5">
                <div className="flex justify-between font-mono-tabular">
                  <span>Saturation</span>
                  <span>{relSaturation > 0 ? `+${relSaturation}` : relSaturation}</span>
                </div>
                <input
                  type="range"
                  min={-50}
                  max={50}
                  step={1}
                  aria-label="Relative saturation"
                  data-testid="batch-slider-saturation"
                  value={relSaturation}
                  onChange={(e) => setRelSaturation(Number(e.target.value))}
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="block space-y-0.5">
                <div className="flex justify-between font-mono-tabular">
                  <span>Vibrance</span>
                  <span>{relVibrance > 0 ? `+${relVibrance}` : relVibrance}</span>
                </div>
                <input
                  type="range"
                  min={-50}
                  max={50}
                  step={1}
                  aria-label="Relative vibrance"
                  data-testid="batch-slider-vibrance"
                  value={relVibrance}
                  onChange={(e) => setRelVibrance(Number(e.target.value))}
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <button
                type="button"
                disabled={bulkBusy || !hasRelativeDelta}
                data-testid="batch-apply-relative-btn"
                onClick={() => void runApplyRelativeAdjustments()}
                className="w-full py-1.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)] hover:text-[var(--mm-accent-fg)] mm-radius transition-colors disabled:opacity-40"
              >
                Apply Relative Adjustments
              </button>
            </div>

            {/* On-Demand Smart Auto Enhance, Lens Optics, Auto-Horizon & RAW AI Denoise */}
            <div className="grid grid-cols-2 gap-1.5 pt-1 border-t border-[var(--mm-border)]/70">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-auto-enhance-btn"
                onClick={() => void runBatchAutoEnhance()}
                title="Face-aware exposure, Smart Lighting, 2-axis WB & ClearView Plus"
                className="inline-flex items-center justify-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <Wand2 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Auto Enhance</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-lens-optics-btn"
                onClick={() => void runBatchLensOptics()}
                title="Apply calibrated Sony / Lensfun distortion, lateral CA, vignetting & radial Lens Sharpness"
                className="inline-flex items-center justify-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <Aperture className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Lens Optics</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-auto-horizon-btn"
                onClick={() => void runBatchAutoHorizon()}
                className="inline-flex items-center justify-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <Compass className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Auto-Horizon</span>
              </button>
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-ai-denoise-btn"
                onClick={() => void runBatchAiDenoise()}
                className="inline-flex items-center justify-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-40"
              >
                <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>AI Denoise</span>
              </button>
            </div>

            {/* Commit Edits Directly to Disk (JPEGs/PNGs/WebPs, auto-skips RAWs & unedited) */}
            <div className="pt-1 border-t border-[var(--mm-border)]/70 space-y-1.5">
              <button
                type="button"
                disabled={bulkBusy}
                data-testid="batch-commit-edits-btn"
                onClick={() => setBatchCommitConfirmOpen((v) => !v)}
                title="Bake active Mirrormere edits directly onto selected JPG/PNG/WebP files on disk (auto-skips RAWs, videos, and unedited photos)"
                className="w-full inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 font-medium border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/20 mm-radius disabled:opacity-40"
              >
                <FileCheck2 className="w-3.5 h-3.5" />
                <span>Commit Edits to File…</span>
              </button>

              {batchCommitConfirmOpen && (
                <div
                  data-testid="batch-commit-confirm-box"
                  className="p-2 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/10 mm-radius space-y-2 text-[11px]"
                >
                  <div className="text-[var(--mm-fg)] leading-snug">
                    Overwrite edited JPG/PNG/WebP files on disk and reset their edit stacks?
                    {selectedAssets.length > 0 && replaceableSelectedCount < ids.length && (
                      <span className="block text-[10px] text-[var(--mm-fg-muted)] mt-0.5">
                        {replaceableSelectedCount} eligible raster(s); RAWs, videos &amp; unedited photos will be skipped automatically.
                      </span>
                    )}
                  </div>
                  <label className="flex items-start gap-1.5 text-[10px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={batchCommitKeepBackup}
                      data-testid="batch-commit-keep-backup"
                      onChange={(e) => setBatchCommitKeepBackup(e.target.checked)}
                      className="accent-[var(--mm-accent)] mt-0.5"
                    />
                    <span>Keep hidden safety backups inside Mirrormere</span>
                  </label>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={bulkBusy}
                      data-testid="batch-commit-confirm-btn"
                      onClick={() => void runBatchCommitEdits()}
                      className="flex-1 py-1 px-2 font-semibold bg-[var(--mm-warning)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
                    >
                      Commit Now
                    </button>
                    <button
                      type="button"
                      onClick={() => setBatchCommitConfirmOpen(false)}
                      className="px-2.5 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

      {/* Quick Rate 0-5 */}
      <div className="flex items-center gap-0.5" role="group" aria-label="Bulk rate">
        {[0, 1, 2, 3, 4, 5].map((r) => (
          <button
            key={r}
            type="button"
            disabled={bulkBusy}
            data-testid={`bulk-rate-${r}`}
            aria-label={r === 0 ? 'Clear rating for selected' : `Rate selected ${r} stars`}
            onClick={() =>
              void runBulkPatch({ rating: r }, r === 0 ? 'Cleared rating' : `Rated ${r}★`)
            }
            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 mm-text-xs font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-warning)] hover:text-[var(--mm-warning)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
          >
            <span>{r}</span>
            {r > 0 && <Star className="w-2.5 h-2.5 fill-current" />}
          </button>
        ))}
      </div>

      <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

      {/* Pick / Reject / Unflag */}
      <div className="flex items-center gap-1" role="group" aria-label="Bulk flag">
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-flag-pick"
          onClick={() => void runBulkPatch({ flag: 'pick' }, 'Picked')}
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-success)]/50 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
        >
          <Check className="w-3 h-3" />
          <span>Pick</span>
        </button>
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-flag-reject"
          onClick={() => void runBulkPatch({ flag: 'reject' }, 'Rejected')}
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
        >
          <X className="w-3 h-3" />
          <span>Reject</span>
        </button>
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-flag-none"
          onClick={() => void runBulkPatch({ flag: 'none' }, 'Unflagged')}
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] bg-[var(--mm-bg)] mm-radius disabled:opacity-50"
        >
          <Flag className="w-3 h-3" />
          <span>Unflag</span>
        </button>
      </div>

      <span className="h-4 w-px bg-[var(--mm-border)]" aria-hidden="true" />

      {/* Add to Collection Popover */}
      <div className="relative">
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-add-collection-btn"
          onClick={() => void handleToggleBulkCollections()}
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <FolderPlus className="w-3 h-3 text-[var(--mm-accent)]" />
          <span>Add to Collection</span>
        </button>
        {bulkCollectionOpen && (
          <div
            data-testid="bulk-collection-popover"
            className="absolute bottom-full right-0 mb-1.5 w-52 max-h-48 overflow-y-auto z-40 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-xl mm-radius py-1"
          >
            {bulkCollectionsList.length === 0 ? (
              <div className="px-3 py-2 mm-text-xs text-[var(--mm-fg-muted)]">
                No manual collections yet
              </div>
            ) : (
              bulkCollectionsList.map((col) => (
                <button
                  key={col.id}
                  type="button"
                  data-testid={`bulk-collection-option-${col.id}`}
                  onClick={() => void runBulkAddToCollection(col)}
                  className="w-full px-3 py-1.5 text-left mm-text-xs hover:bg-[var(--mm-bg)] truncate"
                >
                  {col.name}
                </button>
              ))
            )}
          </div>
        )}
      </div>

      {/* Compare Side-by-Side (2-12 selected photos) */}
      {onCompareAssets && selectedIds.size >= 2 && selectedIds.size <= 12 && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="timeline-compare-btn"
          onClick={() => {
            if (selectedAssets.length >= 2) {
              onCompareAssets(selectedAssets);
            }
          }}
          title="Compare selected photos side-by-side"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Columns2 className="w-3 h-3" />
          <span>Compare</span>
        </button>
      )}

      {/* Pick Best Shot (2-12 selected photos) */}
      {onOpenCloudApproval && selectedIds.size >= 2 && selectedIds.size <= 12 && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="timeline-pick-best-shot-btn"
          onClick={() => {
            if (selectedAssets.length < 2) return;
            onOpenCloudApproval({
              operationType: 'cloud_burst_score',
              assets: selectedAssets,
              bestShotContext: {
                source: sourceContext === 'folders' ? 'folders' : 'timeline',
                onAssetsPatched,
              },
            });
          }}
          title="Ask Cloud AI to compare these selected photos and pick the best shot"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/25 mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Sparkles className="w-3 h-3" />
          <span>Pick Best Shot</span>
        </button>
      )}

      {/* Set GPS Location */}
      {onSetLocation && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-geotag-btn"
          onClick={() => {
            if (selectedAssets.length > 0) onSetLocation(selectedAssets);
          }}
          title="Set or recommend GPS location for selected photos"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <MapPin className="w-3 h-3 text-[var(--mm-accent)]" />
          <span>Set Location</span>
        </button>
      )}

      {/* Edit Capture Date */}
      {onEditDate && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-edit-date-btn"
          onClick={() => {
            if (selectedAssets.length > 0) onEditDate(selectedAssets);
          }}
          title="Edit capture date & EXIF DateTimeOriginal for selected photos"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Calendar className="w-3 h-3 text-[var(--mm-accent)]" />
          <span>Edit Date</span>
        </button>
      )}

      {/* Share Selected */}
      {onShareAssets && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-share-btn"
          onClick={() => {
            const title =
              ids.length === 1
                ? (assets.find((a) => a.id === ids[0])?.filename ?? 'Shared Photo')
                : `${ids.length} Selected Photos`;
            onShareAssets(ids, title);
          }}
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Share2 className="w-3 h-3" />
          <span>Share</span>
        </button>
      )}

      {/* Share All Matching (uses GET /api/assets/ids to eliminate page cap) */}
      {onShareAllMatching && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-share-all-matching-btn"
          onClick={() => void runShareAllMatching()}
          title="Share all matching photos across all pages"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Share2 className="w-3 h-3 text-[var(--mm-accent)]" />
          <span>
            Share All
            {totalMatchingCount && totalMatchingCount > ids.length
              ? ` (${totalMatchingCount.toLocaleString()})`
              : ''}
          </span>
        </button>
      )}

      {/* Export JPEGs to Library (with optional Deferred RAW AI Denoise) */}
      {onBatchExportAssets && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-export-library-btn"
          onClick={() => {
            if (selectedAssets.length > 0) onBatchExportAssets(selectedAssets);
          }}
          title="Export edited JPEGs to another library with optional deferred RAW AI Denoise"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <ImageDown className="w-3 h-3" />
          <span>Export JPEGs</span>
        </button>
      )}

      {/* Export .xmp */}
      <button
        type="button"
        disabled={bulkBusy}
        data-testid="bulk-export-xmp-btn"
        onClick={() => void runBulkExportXmp()}
        className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
      >
        <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
        <span>Export .xmp</span>
      </button>

      {/* Re-tag */}
      <button
        type="button"
        disabled={bulkBusy}
        data-testid="bulk-retag-btn"
        onClick={() => void runBulkRetag()}
        className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50 whitespace-nowrap"
      >
        <RefreshCw className="w-3 h-3 text-[var(--mm-accent)]" />
        <span>Re-tag</span>
      </button>

      {/* Delete Selected from Disk (Move to Trash or Permanent) */}
      {onDeleteAssets && (
        <button
          type="button"
          disabled={bulkBusy}
          data-testid="bulk-delete-btn"
          onClick={() => {
            if (selectedAssets.length > 0) onDeleteAssets(selectedAssets);
          }}
          title="Move selected photos to Trash or permanently delete from disk (Ctrl+Backspace)"
          className="inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs font-medium border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/22 mm-radius disabled:opacity-50 whitespace-nowrap"
        >
          <Trash2 className="w-3 h-3" />
          <span>Delete…</span>
        </button>
      )}

      {bulkFeedback && (
        <span
          data-testid="bulk-feedback"
          className="mm-text-xs text-[var(--mm-success)] font-medium whitespace-nowrap"
        >
          {bulkFeedback}
        </span>
      )}
    </div>
  );
}
