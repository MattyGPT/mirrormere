import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { AssetDetail, AssetSummary } from '../../api/types';
import { LoupeView } from '../LoupeView';

const ASSET_A: AssetSummary = {
  id: 501,
  library_id: 1,
  rel_path: '2026/20261116_170845_OppoFindX9Ultra.jpg',
  filename: '20261116_170845_OppoFindX9Ultra.jpg',
  media_type: 'photo',
  width: 5888,
  height: 4416,
  aspect_ratio: 1.333,
  captured_at: '2026-11-16T23:08:45Z',
  rating: 0,
  flag: 'reject',
  has_live_photo: true,
  has_raw_pair: false,
  location_short: null,
  scene_summary: null,
  blurhash_or_color: '#1e2433',
  micro_url: '/media/micro/501.webp',
  grid_url: '/media/grid/501.webp',
};

const DETAIL_A: AssetDetail = {
  ...ASSET_A,
  loupe_url: '/media/loupe/501.webp',
  original_url: '/media/original/501.jpg',
  live_video_url: '/media/original/502',
  byte_size: 6_330_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [],
  active_edit_stack: null,
  variants: [],
  edit_proposals: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

function renderLoupe(onAssetDeleted = vi.fn(), onClose = vi.fn()) {
  vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
    asset_id: 501,
    active_stack: null,
    stack_history: [],
    variants: [],
    proposals: [],
    shadow_xmp_exists: false,
  });
  vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });

  return render(
    <LoupeView
      summary={ASSET_A}
      detail={DETAIL_A}
      loadingDetail={false}
      index={0}
      totalCount={2}
      hasPrev={false}
      hasNext={true}
      inspectorOpen={true}
      playToggleSeq={0}
      onClose={onClose}
      onPrev={vi.fn()}
      onNext={vi.fn()}
      onToggleInspector={vi.fn()}
      onRate={vi.fn()}
      onFlag={vi.fn()}
      onSaveCaption={vi.fn()}
      onRetagVlm={vi.fn()}
      onAssetDeleted={onAssetDeleted}
    />,
  );
}

describe('LoupeView Delete from Disk', () => {
  it('opens confirmation modal from toolbar button, defaults to Trash mode, and calls deleteAsset', async () => {
    const onAssetDeleted = vi.fn();
    const deleteSpy = vi.spyOn(apiClient, 'deleteAsset').mockResolvedValue({
      asset_id: 501,
      deleted_asset_ids: [501, 502],
      mode: 'trash',
      deleted_paths: ['/photos/2026/20261116_170845_OppoFindX9Ultra.jpg'],
      trash_paths: ['/Trash/files/20261116_170845_OppoFindX9Ultra.jpg'],
      already_missing: false,
    });

    renderLoupe(onAssetDeleted);

    // Click toolbar Delete button
    fireEvent.click(screen.getByTestId('loupe-delete-btn'));
    expect(screen.getByTestId('loupe-delete-modal')).toBeInTheDocument();
    expect(screen.getByText(/Move Photo to System Trash\?/i)).toBeInTheDocument();
    expect(screen.getByText(/paired motion video clip will also be removed/i)).toBeInTheDocument();

    // Cancel closes modal without calling API
    fireEvent.click(screen.getByTestId('loupe-delete-cancel-btn'));
    expect(screen.queryByTestId('loupe-delete-modal')).not.toBeInTheDocument();
    expect(deleteSpy).not.toHaveBeenCalled();

    // Open via Inspector Delete button and confirm Trash
    fireEvent.click(screen.getByTestId('inspector-delete-btn'));
    expect(screen.getByTestId('loupe-delete-modal')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('loupe-delete-confirm-btn'));

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(501, {
        confirm: true,
        mode: 'trash',
        include_paired_files: true,
      });
    });

    await waitFor(() => {
      expect(onAssetDeleted).toHaveBeenCalledWith(
        expect.objectContaining({ asset_id: 501, mode: 'trash' }),
        '20261116_170845_OppoFindX9Ultra.jpg',
      );
    });
  });

  it('supports Del key shortcut, Escape closes only the modal, and permanent checkbox switches mode', async () => {
    const onAssetDeleted = vi.fn();
    const onClose = vi.fn();
    const deleteSpy = vi.spyOn(apiClient, 'deleteAsset').mockResolvedValue({
      asset_id: 501,
      deleted_asset_ids: [501],
      mode: 'permanent',
      deleted_paths: ['/photos/2026/20261116_170845_OppoFindX9Ultra.jpg'],
      trash_paths: [],
      already_missing: false,
    });

    renderLoupe(onAssetDeleted, onClose);

    // Press Delete key to open confirmation dialog
    fireEvent.keyDown(window, { key: 'Delete' });
    expect(screen.getByTestId('loupe-delete-modal')).toBeInTheDocument();

    // Escape closes modal without closing Loupe
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('loupe-delete-modal')).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();

    // Re-open, opt into permanent delete, and confirm
    fireEvent.keyDown(window, { key: 'Delete' });
    fireEvent.click(screen.getByTestId('loupe-delete-permanent-checkbox'));
    expect(screen.getByText(/Delete Permanently from Disk\?/i)).toBeInTheDocument();
    expect(screen.getByTestId('loupe-delete-confirm-btn')).toHaveTextContent('Delete Permanently');

    fireEvent.click(screen.getByTestId('loupe-delete-confirm-btn'));

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(501, {
        confirm: true,
        mode: 'permanent',
        include_paired_files: true,
      });
    });
  });
});
