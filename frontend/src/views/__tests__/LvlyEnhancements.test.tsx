import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as geoApi from '../../api/geo';
import { DEFAULT_PARAMETRIC_RECIPE, type AssetSummary } from '../../api/types';
import { CompareSelectedModal } from '../../components/CompareSelectedModal';
import { EditDateModal } from '../../components/EditDateModal';
import {
  computeRecipeLuminanceBins,
  LuminanceHistogram,
} from '../../components/LuminanceHistogram';
import { DuplicatesView } from '../DuplicatesView';

function makeAsset(overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id: 1,
    library_id: 1,
    rel_path: '2024/photo1.jpg',
    filename: 'photo1.jpg',
    media_type: 'photo',
    width: 4000,
    height: 3000,
    aspect_ratio: 4 / 3,
    captured_at: '2024-06-15T10:30:00.000Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: null,
    scene_summary: null,
    blurhash_or_color: null,
    micro_url: '/media/proxy/1/micro_320',
    grid_url: '/media/proxy/1/grid_640',
    sharpness_score: 85.4,
    byte_size: 2_527_068,
    ...overrides,
  };
}

describe('LVLY-inspired Darkroom, Compare, Date Shift & Clean Up enhancements', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('computes 64-bin luminance histogram and shifts median brighter on +EV', () => {
    const dark = new Uint8Array(256).fill(60);
    const neutral = computeRecipeLuminanceBins(dark, DEFAULT_PARAMETRIC_RECIPE);
    const brighter = computeRecipeLuminanceBins(dark, {
      ...DEFAULT_PARAMETRIC_RECIPE,
      exposure_ev: 1.0,
    });
    expect(neutral.bins).toHaveLength(64);
    expect(brighter.medianBin).toBeGreaterThan(neutral.medianBin);

    render(<LuminanceHistogram imageUrl={null} recipe={DEFAULT_PARAMETRIC_RECIPE} />);
    expect(screen.getByTestId('loupe-luminance-histogram')).toBeInTheDocument();
  });

  it('supports Shift Dates mode with live preview in EditDateModal', async () => {
    vi.spyOn(geoApi, 'getDateSuggestions').mockResolvedValue({
      suggestions: [],
      folder_year: null,
    });
    const updateSpy = vi.spyOn(geoApi, 'updateAssetsCaptureDate').mockResolvedValue({
      updated_count: 2,
      exif_written_count: 0,
      exif_queued_count: 2,
      failed_count: 0,
      captured_at: '2024-06-15T13:30:00.000Z',
      results: [],
    });
    const onUpdated = vi.fn();
    const onClose = vi.fn();

    render(
      <EditDateModal
        open
        assets={[
          makeAsset({ id: 10, date_conflict_year: 2026 }),
          makeAsset({ id: 11, filename: 'photo2.jpg', captured_at: '2024-06-15T10:35:00.000Z' }),
        ]}
        onUpdated={onUpdated}
        onClose={onClose}
      />,
    );

    expect(screen.getByText(/alternate source says 2026/i)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('edit-date-mode-shift'));
    fireEvent.change(screen.getByTestId('edit-date-shift-amount'), { target: { value: '3' } });
    expect(screen.getByTestId('edit-date-shift-preview')).toHaveTextContent('2024-06-15 13:30:00');

    fireEvent.click(screen.getByTestId('edit-date-save-btn'));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        asset_ids: [10, 11],
        mode: 'shift',
        shift_amount: 3,
        shift_unit: 'hours',
      }),
    );
  });

  it('supports Anchor Best mode and exact-byte file size toggle in CompareSelectedModal', () => {
    const assets = [
      makeAsset({ id: 1, filename: 'a.jpg', sharpness_score: 40, byte_size: 2_527_068 }),
      makeAsset({ id: 2, filename: 'b.jpg', sharpness_score: 95, byte_size: 3_100_420 }),
      makeAsset({ id: 3, filename: 'c.jpg', sharpness_score: 60, byte_size: 1_900_000 }),
    ];
    render(
      <CompareSelectedModal
        isOpen
        assets={assets}
        mode="library"
        onClose={vi.fn()}
      />,
    );

    // Toggle exact bytes on file size badge
    const sizeBtn = screen.getByTestId('compare-filesize-1');
    expect(sizeBtn).toHaveTextContent('2.53 MB');
    fireEvent.click(sizeBtn);
    expect(sizeBtn).toHaveTextContent('2,527,068 bytes');

    // Toggle Anchor Best 2-pane mode
    fireEvent.click(screen.getByTestId('compare-anchor-best-btn'));
    expect(screen.getByTestId('compare-anchor-filmstrip')).toBeInTheDocument();
    // Sharpest (#2) + first alternate (#1) shown; #3 hidden until selected
    expect(screen.getByTestId('compare-card-2')).toBeInTheDocument();
    expect(screen.getByTestId('compare-card-1')).toBeInTheDocument();
    expect(screen.queryByTestId('compare-card-3')).not.toBeInTheDocument();
  });

  it('surfaces Clean Up tabs, Keep dismissal, and Review Again in DuplicatesView', async () => {
    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({
      items: [],
      total_count: 0,
    });
    vi.spyOn(apiClient, 'getCleanupSummary').mockResolvedValue({
      total_candidates: 2,
      duplicate_groups: 0,
      duplicate_redundant_assets: 0,
      quality_count: 1,
      clutter_count: 0,
      date_conflict_count: 1,
      dismissed_count: 0,
    });
    const darkAsset = makeAsset({ id: 77, filename: 'dark_pocket.jpg', quality_issue: 'too_dark' });
    vi.spyOn(apiClient, 'getCleanupItems').mockResolvedValue({
      category: 'quality',
      items: [{ asset: darkAsset, category: 'quality', reason: 'Too dark' }],
      total_count: 1,
    });
    const keepSpy = vi.spyOn(apiClient, 'keepCleanupItems').mockResolvedValue({
      updated_count: 1,
      dismissed_count: 1,
    });

    render(<DuplicatesView />);

    await waitFor(() => expect(screen.getByTestId('cleanup-total-badge')).toHaveTextContent('2 Clean Up'));

    fireEvent.click(screen.getByTestId('cleanup-tab-quality'));
    await waitFor(() => expect(screen.getByTestId('cleanup-card-77')).toBeInTheDocument());
    expect(screen.getByText('Too dark')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('cleanup-keep-77'));
    await waitFor(() => expect(keepSpy).toHaveBeenCalledWith([77]));
    expect(screen.queryByTestId('cleanup-card-77')).not.toBeInTheDocument();
  });
});
