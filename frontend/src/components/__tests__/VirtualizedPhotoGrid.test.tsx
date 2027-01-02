import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { studioApi } from '../../api/studio';
import { DEFAULT_PARAMETRIC_RECIPE, type AssetSummary, type ParametricRecipe } from '../../api/types';
import {
  COPIED_RECIPE_STORAGE_KEY,
  resetAppStore,
  useAppStore,
} from '../../stores/appStore';
import { BatchDevelopBar } from '../BatchDevelopBar';
import {
  buildAssetImageUrls,
  buildGridVirtualRows,
  formatDaySectionHeader,
  VirtualizedPhotoGrid,
} from '../VirtualizedPhotoGrid';

function makeAsset(
  id: number,
  overrides: Partial<AssetSummary> = {},
): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2026/Japan/IMG_${id}.JPG`,
    filename: `IMG_${id}.JPG`,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2026-10-14T09:15:00Z',
    rating: 4,
    flag: 'pick',
    has_live_photo: false,
    has_raw_pair: true,
    has_motion_photo: false,
    location_short: 'Kyoto, Japan',
    scene_summary: 'Temple walk',
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${id}/micro_320`,
    grid_url: `/media/proxy/${id}/grid_640`,
    edit_proxy_rev: 0,
    ...overrides,
  };
}

describe('VirtualizedPhotoGrid & BatchDevelopBar', () => {
  beforeEach(() => {
    resetAppStore();
    try {
      window.sessionStorage.clear();
      window.localStorage.clear();
    } catch {
      // ignore
    }
    vi.restoreAllMocks();
  });

  afterEach(() => {
    resetAppStore();
    vi.restoreAllMocks();
  });

  it('builds responsive srcSet (micro_320, grid_640, grid_1280) with ?rev= cache-busting when edit_proxy_rev > 0', () => {
    const clean = makeAsset(10, { edit_proxy_rev: 0 });
    const cleanUrls = buildAssetImageUrls(clean);
    expect(cleanUrls.src).toBe('/media/proxy/10/grid_640');
    expect(cleanUrls.srcSet).toBe(
      '/media/proxy/10/micro_320 320w, /media/proxy/10/grid_640 640w, /media/proxy/10/grid_1280 1280w',
    );
    expect(cleanUrls.src).not.toContain('rev=');

    const edited = makeAsset(11, { edit_proxy_rev: 4 });
    const editedUrls = buildAssetImageUrls(edited);
    expect(editedUrls.src).toBe('/media/proxy/11/grid_640?rev=4');
    expect(editedUrls.srcSet).toBe(
      '/media/proxy/11/micro_320?rev=4 320w, /media/proxy/11/grid_640?rev=4 640w, /media/proxy/11/grid_1280?rev=4 1280w',
    );
  });

  it('packs justified aspect-ratio rows without portrait cropping and switches cleanly to square grid', () => {
    const portrait = makeAsset(1, { width: 3000, height: 4500, aspect_ratio: 0.667 });
    const landscape = makeAsset(2, { width: 6000, height: 4000, aspect_ratio: 1.5 });
    const wide = makeAsset(3, { width: 6000, height: 3000, aspect_ratio: 2.0 });

    const justified = buildGridVirtualRows({
      assets: [portrait, landscape, wide],
      contentWidth: 1000,
      layoutMode: 'justified',
      density: 'balanced',
      columns: 5,
      gap: 8,
      groupByDay: true,
    });

    // Day header + justified photo row
    expect(justified[0]?.type).toBe('header');
    const row = justified[1];
    expect(row?.type).toBe('row');
    if (row?.type === 'row') {
      const [pTile, lTile] = row.items;
      expect(pTile!.widthPx).toBeLessThan(lTile!.widthPx);
      expect(pTile!.heightPx).toBe(lTile!.heightPx);
      // Portrait width/height stays close to 0.667 (not cropped to 1:1 square!)
      expect(pTile!.widthPx / pTile!.heightPx).toBeLessThan(0.8);
    }

    const square = buildGridVirtualRows({
      assets: [portrait, landscape, wide],
      contentWidth: 1000,
      layoutMode: 'square',
      density: 'balanced',
      columns: 4,
      gap: 8,
      groupByDay: false,
    });

    expect(square).toHaveLength(1);
    const sqRow = square[0];
    if (sqRow?.type === 'row') {
      expect(sqRow.items[0]!.widthPx).toBe(sqRow.items[0]!.heightPx);
      expect(sqRow.items[0]!.widthPx).toBe(sqRow.items[1]!.widthPx);
    }
  });

  it('renders Day/Location headers with per-day select-all, single-click Loupe, modifier multi-select, badge modes, and auto-clears selection on filter change', () => {
    const assets: AssetSummary[] = [
      makeAsset(201, {
        captured_at: '2026-10-14T10:00:00Z',
        location_short: 'Kyoto, Japan',
        edit_proxy_rev: 3,
        has_motion_photo: true,
      }),
      makeAsset(202, {
        captured_at: '2026-10-14T11:30:00Z',
        location_short: 'Kyoto, Japan',
        has_raw_pair: true,
      }),
      makeAsset(203, {
        captured_at: '2026-10-15T14:00:00Z',
        location_short: 'Osaka, Japan',
        has_raw_pair: false,
      }),
    ];

    const onOpenAsset = vi.fn();

    function GridHarness({ resetKey }: { resetKey: string }) {
      const [selectedIndex, setSelectedIndex] = useState(0);
      const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
      return (
        <div>
          <span data-testid="selected-ids-out">{Array.from(selectedIds).sort().join(',')}</span>
          <VirtualizedPhotoGrid
            assets={assets}
            selectedIndex={selectedIndex}
            selectedIds={selectedIds}
            onSelectIndex={setSelectedIndex}
            onOpenAsset={onOpenAsset}
            onSelectedIdsChange={setSelectedIds}
            columns={4}
            groupByDay={true}
            selectionResetKey={resetKey}
          />
        </div>
      );
    }

    const { rerender } = render(<GridHarness resetKey="filter-a" />);

    // Verify Day/Location section headers
    const oct14 = formatDaySectionHeader('2026-10-14T10:00:00Z');
    expect(oct14.label).toBe('Wed, Oct 14, 2026');
    expect(screen.getByTestId('day-header-2026-10-14')).toHaveTextContent(
      'Wed, Oct 14, 2026 — Kyoto, Japan',
    );
    expect(screen.getByTestId('day-header-2026-10-15')).toHaveTextContent(
      'Thu, Oct 15, 2026 — Osaka, Japan',
    );

    // Responsive srcSet + ?rev=3 cache-busting on tile 201 img
    const img201 = screen.getByAltText('IMG_201.JPG') as HTMLImageElement;
    expect(img201.getAttribute('src')).toBe('/media/proxy/201/grid_640?rev=3');
    expect(img201.getAttribute('srcset')).toContain('/media/proxy/201/grid_1280?rev=3 1280w');

    // Badge density: default 'all' shows RAW, MOTION, and stars
    expect(screen.getByTestId('motion-badge-201')).toHaveTextContent('MOTION');
    expect(screen.getAllByText('RAW').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByTestId('tile-stars-201')).toBeInTheDocument();

    // Cycle badge density -> minimal hides RAW, keeps MOTION & stars -> none hides all
    useAppStore.getState().setBadgeOverlayMode('minimal');
    rerender(<GridHarness resetKey="filter-a" />);
    expect(screen.queryByText('RAW')).not.toBeInTheDocument();
    expect(screen.getByTestId('motion-badge-201')).toBeInTheDocument();

    useAppStore.getState().setBadgeOverlayMode('none');
    rerender(<GridHarness resetKey="filter-a" />);
    expect(screen.queryByTestId('motion-badge-201')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tile-stars-201')).not.toBeInTheDocument();

    useAppStore.getState().setBadgeOverlayMode('all');

    // Single-click on a tile opens Loupe
    fireEvent.click(screen.getByTestId('asset-tile-201'));
    expect(onOpenAsset).toHaveBeenCalledWith(0);

    // Per-day select-all selects 201 and 202 (NOT 203)
    fireEvent.click(screen.getByTestId('day-select-2026-10-14'));
    expect(screen.getByTestId('selected-ids-out')).toHaveTextContent('201,202');

    // Ctrl+click toggles 203 on without opening Loupe
    const opensBefore = onOpenAsset.mock.calls.length;
    fireEvent.click(screen.getByTestId('asset-tile-203'), { ctrlKey: true });
    expect(screen.getByTestId('selected-ids-out')).toHaveTextContent('201,202,203');
    expect(onOpenAsset).toHaveBeenCalledTimes(opensBefore);

    // Filter/search reset key change automatically clears selectedIds
    rerender(<GridHarness resetKey="filter-b" />);
    expect(screen.getByTestId('selected-ids-out')).toHaveTextContent('');
  });

  it('supports rubber-band drag-marquee multi-select and optional HTML5 drag-and-drop payload', () => {
    const assets = [makeAsset(301), makeAsset(302), makeAsset(303)];
    const onOpenAsset = vi.fn();
    const onSelectedIdsChange = vi.fn();

    const { unmount } = render(
      <VirtualizedPhotoGrid
        assets={assets}
        selectedIndex={0}
        selectedIds={new Set()}
        onSelectIndex={vi.fn()}
        onOpenAsset={onOpenAsset}
        onSelectedIdsChange={onSelectedIdsChange}
        columns={3}
        groupByDay={false}
      />,
    );

    const scroller = screen.getByTestId('timeline-grid-scroller');
    vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      right: 900,
      bottom: 600,
      width: 900,
      height: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    const tileRects: Record<string, DOMRect> = {
      'asset-tile-301': { left: 10, top: 10, right: 110, bottom: 110, width: 100, height: 100, x: 10, y: 10, toJSON: () => ({}) },
      'asset-tile-302': { left: 120, top: 10, right: 220, bottom: 110, width: 100, height: 100, x: 120, y: 10, toJSON: () => ({}) },
      'asset-tile-303': { left: 300, top: 10, right: 400, bottom: 110, width: 100, height: 100, x: 300, y: 10, toJSON: () => ({}) },
    };
    for (const [tid, rect] of Object.entries(tileRects)) {
      vi.spyOn(screen.getByTestId(tid), 'getBoundingClientRect').mockReturnValue(rect);
    }

    // Drag rubber-band marquee across tiles 301 and 302 (excluding 303)
    fireEvent.mouseDown(scroller, { button: 0, clientX: 5, clientY: 5 });
    fireEvent.mouseMove(window, { clientX: 180, clientY: 90 });
    expect(screen.getByTestId('grid-marquee-box')).toBeInTheDocument();
    fireEvent.mouseUp(window);

    expect(onSelectedIdsChange).toHaveBeenCalled();
    const lastSelection = onSelectedIdsChange.mock.calls.at(-1)![0] as Set<number>;
    expect(Array.from(lastSelection).sort()).toEqual([301, 302]);
    unmount();

    // HTML5 drag-and-drop mode passes all selected IDs when dragging a selected tile
    const onTileDragStart = vi.fn();
    render(
      <VirtualizedPhotoGrid
        assets={assets}
        selectedIndex={0}
        selectedIds={new Set([301, 303])}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onSelectedIdsChange={vi.fn()}
        columns={3}
        groupByDay={false}
        draggableTiles={true}
        onTileDragStart={onTileDragStart}
      />,
    );

    const tile301 = screen.getByTestId('asset-tile-301');
    expect(tile301).toHaveAttribute('draggable', 'true');
    fireEvent.dragStart(tile301);
    expect(onTileDragStart).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ id: 301 }),
      expect.arrayContaining([301, 303]),
    );
  });

  it('BatchDevelopBar wires House Style, Presets, Relative Adjustments, Auto-Horizon, AI Denoise, Copy/Paste Sync, and Share All Matching', async () => {
    const assets = [makeAsset(401), makeAsset(402)];
    const onAssetsEdited = vi.fn();
    const onShareAllMatching = vi.fn().mockResolvedValue(undefined);

    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue([
      {
        id: 12,
        slug: 'portra-warm',
        name: 'Portra Warm',
        category: 'Film',
        recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.25, temp_shift: 8 },
        is_house_style: false,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ]);
    const batchEditSpy = vi.spyOn(studioApi, 'batchEditAssets').mockResolvedValue({
      updated_count: 2,
      asset_ids: [401, 402],
      skipped_asset_ids: [],
      preset_applied: 'House Style',
    });
    const horizonSpy = vi.spyOn(studioApi, 'batchAutoHorizon').mockResolvedValue({
      items: [
        { asset_id: 401, angle_deg: 1.4, confidence: 0.92, applied: true },
        { asset_id: 402, angle_deg: 0.0, confidence: 0.2, applied: false },
      ],
      applied_count: 1,
    });
    const denoiseSpy = vi.spyOn(studioApi, 'batchAiDenoise').mockResolvedValue({
      queued_count: 2,
      cached_count: 0,
      items: [],
    });
    const copiedFromLoupe: ParametricRecipe = {
      ...DEFAULT_PARAMETRIC_RECIPE,
      exposure_ev: 0.4,
      contrast: 12,
      vibrance: 15,
    };
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 401,
      active_stack: {
        id: 9,
        asset_id: 401,
        version: 1,
        source: 'user',
        is_active: true,
        recipe: copiedFromLoupe,
        note: null,
        created_at: '2026-01-01T00:00:00Z',
      },
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });

    render(
      <BatchDevelopBar
        assets={assets}
        selectedIds={new Set([401, 402])}
        totalMatchingCount={500}
        onSelectAllLoaded={vi.fn()}
        onClearSelection={vi.fn()}
        onAssetsEdited={onAssetsEdited}
        onShareAllMatching={onShareAllMatching}
      />,
    );

    // Open Develop popover
    fireEvent.click(screen.getByTestId('batch-develop-toggle-btn'));
    expect(await screen.findByTestId('batch-develop-popover')).toBeInTheDocument();

    // 1. Apply House Style
    fireEvent.click(screen.getByTestId('batch-house-style-btn'));
    await waitFor(() => {
      expect(batchEditSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        mode: 'house_style',
      });
    });

    // 2. Apply Preset
    await waitFor(() => {
      expect(screen.getByRole('option', { name: 'Portra Warm' })).toBeInTheDocument();
    });
    fireEvent.change(screen.getByTestId('batch-preset-select'), { target: { value: '12' } });
    fireEvent.click(screen.getByTestId('batch-preset-apply-btn'));
    await waitFor(() => {
      expect(batchEditSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        mode: 'preset',
        preset_id: 12,
      });
    });

    // 3. Relative Quick Mass Adjustments
    fireEvent.change(screen.getByTestId('batch-slider-exposure'), { target: { value: '0.5' } });
    fireEvent.change(screen.getByTestId('batch-slider-temp'), { target: { value: '10' } });
    fireEvent.change(screen.getByTestId('batch-slider-saturation'), { target: { value: '-5' } });
    fireEvent.change(screen.getByTestId('batch-slider-vibrance'), { target: { value: '12' } });
    fireEvent.click(screen.getByTestId('batch-apply-relative-btn'));
    await waitFor(() => {
      expect(batchEditSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        mode: 'relative',
        adjustments: {
          exposure_ev: 0.5,
          temp_shift: 10,
          saturation: -5,
          vibrance: 12,
        },
      });
    });

    // 4. Auto-Horizon Straighten
    fireEvent.click(screen.getByTestId('batch-auto-horizon-btn'));
    await waitFor(() => {
      expect(horizonSpy).toHaveBeenCalledWith({ asset_ids: [401, 402], apply: true });
    });

    // 4b. On-demand Smart Auto Enhance & Lens Optics
    const autoEnhanceSpy = vi.spyOn(studioApi, 'batchAutoEnhance').mockResolvedValue({
      updated_count: 2,
      skipped_count: 0,
      asset_ids: [401, 402],
    });
    const lensOpticsSpy = vi.spyOn(studioApi, 'batchLensOptics').mockResolvedValue({
      updated_count: 2,
      matched_profiles_count: 2,
      asset_ids: [401, 402],
    });
    fireEvent.click(screen.getByTestId('batch-auto-enhance-btn'));
    await waitFor(() => {
      expect(autoEnhanceSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        include_film_look: false,
        auto_optics: false,
      });
    });
    fireEvent.click(screen.getByTestId('batch-lens-optics-btn'));
    await waitFor(() => {
      expect(lensOpticsSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        enable: true,
        apply_recommended_sharpness: true,
      });
    });

    // 5. Queue RAW AI Denoise
    fireEvent.click(screen.getByTestId('batch-ai-denoise-btn'));
    await waitFor(() => {
      expect(denoiseSpy).toHaveBeenCalledWith({ asset_ids: [401, 402], amount: 50 });
    });

    // 5b. Batch Commit Edits to File (with confirmation & safety backup)
    const batchCommitSpy = vi.spyOn(studioApi, 'batchCommitEdits').mockResolvedValue({
      committed_count: 2,
      skipped_count: 0,
      committed_asset_ids: [401, 402],
      skipped: [],
    });
    fireEvent.click(screen.getByTestId('batch-commit-edits-btn'));
    expect(screen.getByTestId('batch-commit-keep-backup')).toBeChecked();
    fireEvent.click(screen.getByTestId('batch-commit-confirm-btn'));
    await waitFor(() => {
      expect(batchCommitSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        confirm: true,
        keep_backup: true,
        append_mirrormere_exif: true,
        quality: 95,
      });
    });

    // 6. Copy & Paste/Sync Settings (persisted to sessionStorage mm_copied_recipe)
    fireEvent.click(screen.getByTestId('batch-copy-settings-btn'));
    await waitFor(() => {
      expect(window.sessionStorage.getItem(COPIED_RECIPE_STORAGE_KEY)).toContain('"exposure_ev":0.4');
    });

    fireEvent.click(screen.getByTestId('batch-paste-settings-btn'));
    await waitFor(() => {
      expect(batchEditSpy).toHaveBeenCalledWith({
        asset_ids: [401, 402],
        mode: 'absolute',
        recipe: copiedFromLoupe,
      });
    });

    expect(onAssetsEdited).toHaveBeenCalled();

    // 7. Share All Matching
    fireEvent.click(screen.getByTestId('bulk-share-all-matching-btn'));
    expect(onShareAllMatching).toHaveBeenCalledTimes(1);
  });
});
