import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as foldersApiModule from '../../api/folders';
import type { AssetSummary, Library } from '../../api/types';
import { BatchDeleteModal, type BatchDeleteTarget } from '../BatchDeleteModal';
import { BatchDevelopBar } from '../BatchDevelopBar';
import { FoldersView } from '../../views/FoldersView';
import { TimelineView } from '../../views/TimelineView';

vi.mock('../../api/folders', async () => {
  const actual = await vi.importActual<typeof foldersApiModule>('../../api/folders');
  return {
    ...actual,
    getFolderTree: vi.fn(),
    getFolderAssets: vi.fn(),
    searchFolders: vi.fn(),
  };
});

const mockedGetFolderTree = vi.mocked(foldersApiModule.getFolderTree);
const mockedGetFolderAssets = vi.mocked(foldersApiModule.getFolderAssets);

function makeAsset(id: number, overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2027/Recital/DSC000${id}.ARW`,
    filename: `DSC000${id}.ARW`,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2027-01-02T14:00:00Z',
    rating: 0,
    flag: 'reject',
    file_size: 42_000_000,
    has_live_photo: false,
    has_raw_pair: false,
    location_short: null,
    scene_summary: null,
    blurhash_or_color: null,
    micro_url: null,
    grid_url: null,
    ...overrides,
  };
}

const LIBRARIES: Library[] = [
  {
    id: 1,
    name: 'RAW Shoots',
    root_path: '/photos/raw',
    role: 'main',
    created_at: '2027-01-01T00:00:00Z',
  },
];

describe('Bulk Delete & Rejected Shoot Culling UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mockedGetFolderTree.mockReset();
    mockedGetFolderAssets.mockReset();
  });

  it('BatchDeleteModal previews RAW/byte counts, switches to Permanent Delete, and calls batchDeleteAssets with confirm=true', async () => {
    const previewSpy = vi.spyOn(apiClient, 'previewBatchDelete').mockResolvedValue({
      asset_ids: [101, 102],
      total_assets: 2,
      raw_count: 2,
      companion_count: 0,
      sidecar_count: 2,
      total_bytes: 84_000_000,
      sample_filenames: ['DSC0001.ARW', 'DSC0002.ARW'],
    });
    const deleteSpy = vi.spyOn(apiClient, 'batchDeleteAssets').mockResolvedValue({
      deleted_count: 2,
      deleted_asset_ids: [101, 102],
      failed_count: 0,
      failed: [],
      mode: 'permanent',
      freed_bytes: 84_000_000,
      deleted_sidecars_count: 2,
      already_missing_count: 0,
      trash_paths: [],
    });

    const onClose = vi.fn();
    const onCompleted = vi.fn();
    const target: BatchDeleteTarget = {
      kind: 'rejected',
      libraryId: 1,
      folderPath: '2027/Recital',
      includeSubfolders: true,
      scopeLabel: 'Rejected in Recital',
    };

    render(<BatchDeleteModal target={target} onClose={onClose} onCompleted={onCompleted} />);

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          rejected_only: true,
          library_id: 1,
          folder_path: '2027/Recital',
          include_sidecars: true,
        }),
      );
    });

    expect(screen.getByTestId('batch-delete-count')).toHaveTextContent('2 photos');
    expect(screen.getByTestId('batch-delete-raw-count')).toHaveTextContent('2 RAW');
    expect(screen.getByTestId('batch-delete-bytes')).toHaveTextContent('80.1 MB');

    // Switch from Trash (safe default) to Permanent Delete
    fireEvent.click(screen.getByTestId('batch-delete-mode-permanent'));
    expect(screen.getByTestId('batch-delete-confirm-btn')).toHaveTextContent(
      'Permanently Delete 2 Files',
    );

    fireEvent.click(screen.getByTestId('batch-delete-confirm-btn'));

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          rejected_only: true,
          library_id: 1,
          folder_path: '2027/Recital',
          confirm: true,
          mode: 'permanent',
          include_sidecars: true,
        }),
      );
      expect(onCompleted).toHaveBeenCalledTimes(1);
      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });

  it('BatchDevelopBar shows Delete button and invokes onDeleteAssets with selected items', () => {
    const assets = [makeAsset(1), makeAsset(2)];
    const onDeleteAssets = vi.fn();

    render(
      <BatchDevelopBar
        assets={assets}
        selectedIds={new Set([1, 2])}
        onSelectAllLoaded={vi.fn()}
        onClearSelection={vi.fn()}
        onDeleteAssets={onDeleteAssets}
      />,
    );

    fireEvent.click(screen.getByTestId('bulk-delete-btn'));
    expect(onDeleteAssets).toHaveBeenCalledWith(assets);
  });

  it('TimelineView exposes Rejected filter pill and Delete Rejected action button', () => {
    const assets = [makeAsset(1), makeAsset(2)];
    const onFiltersChange = vi.fn();
    const onDeleteAssets = vi.fn();

    render(
      <TimelineView
        assets={assets}
        totalCount={177}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={4}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'rejected', q: '', libraryId: 1, year: null, month: null }}
        onFiltersChange={onFiltersChange}
        buckets={[]}
        libraries={LIBRARIES}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        onDeleteAssets={onDeleteAssets}
      />,
    );

    expect(screen.getByTestId('quick-filter-rejected')).toBeInTheDocument();
    const purgeBtn = screen.getByTestId('timeline-delete-all-rejected-btn');
    expect(purgeBtn).toHaveTextContent('Delete Rejected (177)');

    fireEvent.click(purgeBtn);
    expect(onDeleteAssets).toHaveBeenCalledWith(
      expect.objectContaining({
        kind: 'rejected',
        libraryId: 1,
      }),
    );
  });

  it('FoldersView exposes Rejected filter pill, Delete Rejected button, and bulk Delete action', async () => {
    const a1 = makeAsset(11, { flag: 'reject' });
    const a2 = makeAsset(12, { flag: 'pick' });

    mockedGetFolderTree.mockResolvedValue({
      libraries: [
        {
          library_id: 1,
          library_name: 'RAW Shoots',
          root_path: '/photos/raw',
          direct_count: 2,
          total_count: 2,
          cover_asset_id: 11,
          children: [],
        },
      ],
    });
    mockedGetFolderAssets.mockResolvedValue({
      items: [a1, a2],
      total: 2,
      rejected_count: 1,
      has_more: false,
      next_offset: null,
    });

    const onDeleteAssets = vi.fn();
    render(<FoldersView onDeleteAssets={onDeleteAssets} />);

    await waitFor(() => {
      expect(screen.getByTestId('folder-filter-reject')).toHaveTextContent('Rejected (1)');
    });

    // Click Rejected filter pill -> re-queries API with flag: 'reject'
    fireEvent.click(screen.getByTestId('folder-filter-reject'));
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_id: 1,
          flag: 'reject',
        }),
        expect.anything(),
      );
    });

    // Click Delete Rejected header button
    fireEvent.click(screen.getByTestId('folder-delete-rejected-btn'));
    expect(onDeleteAssets).toHaveBeenCalledWith(
      expect.objectContaining({
        kind: 'rejected',
        libraryId: 1,
        folderPath: '',
      }),
    );
  });

  it('TimelineView displays live Rejected (N) count badge while browsing All', () => {
    const assets = [makeAsset(1, { flag: 'pick' }), makeAsset(2, { flag: 'reject' })];
    render(
      <TimelineView
        assets={assets}
        totalCount={122}
        rejectedCount={32}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={4}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: 1, year: null, month: null }}
        onFiltersChange={vi.fn()}
        buckets={[]}
        libraries={LIBRARIES}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        onDeleteAssets={vi.fn()}
      />,
    );

    expect(screen.getByTestId('quick-filter-rejected')).toHaveTextContent('Rejected (32)');
  });

  it('BatchDeleteModal offers 1-click Delete Rejected Only toggle when selection mixes kept and rejected photos', async () => {
    const kept = makeAsset(10, { flag: 'pick' });
    const rejected = makeAsset(11, { flag: 'reject' });

    const previewSpy = vi.spyOn(apiClient, 'previewBatchDelete').mockImplementation(async (req) => {
      if (req.rejected_only) {
        return {
          asset_ids: [11],
          total_assets: 1,
          raw_count: 1,
          rejected_count: 1,
          rejected_asset_ids: [11],
          companion_count: 0,
          sidecar_count: 0,
          total_bytes: 42_000_000,
          sample_filenames: ['DSC00011.ARW'],
        };
      }
      return {
        asset_ids: [10, 11],
        total_assets: 2,
        raw_count: 2,
        rejected_count: 1,
        rejected_asset_ids: [11],
        companion_count: 0,
        sidecar_count: 0,
        total_bytes: 84_000_000,
        sample_filenames: ['DSC00010.ARW', 'DSC00011.ARW'],
      };
    });

    const deleteSpy = vi.spyOn(apiClient, 'batchDeleteAssets').mockResolvedValue({
      deleted_count: 1,
      deleted_asset_ids: [11],
      failed_count: 0,
      failed: [],
      mode: 'trash',
      freed_bytes: 42_000_000,
      deleted_sidecars_count: 0,
      already_missing_count: 0,
      trash_paths: ['/trash/DSC00011.ARW'],
    });

    const onCompleted = vi.fn();
    render(
      <BatchDeleteModal
        target={{ kind: 'selection', assetIds: [10, 11], loadedAssets: [kept, rejected] }}
        onClose={vi.fn()}
        onCompleted={onCompleted}
      />,
    );

    await waitFor(() => {
      expect(screen.getByTestId('batch-delete-mixed-selection-banner')).toBeInTheDocument();
    });
    expect(screen.getByTestId('batch-delete-scope-rejected-only')).toHaveTextContent(
      'Delete Rejected Only (1)',
    );

    // Switch to Rejected Only -> re-previews and deletes ONLY rejected IDs
    fireEvent.click(screen.getByTestId('batch-delete-scope-rejected-only'));
    await waitFor(() => {
      expect(previewSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ asset_ids: [10, 11], rejected_only: true }),
      );
      expect(screen.getByTestId('batch-delete-count')).toHaveTextContent('1 photo');
    });

    fireEvent.click(screen.getByTestId('batch-delete-confirm-btn'));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          asset_ids: [10, 11],
          rejected_only: true,
          confirm: true,
          mode: 'trash',
        }),
      );
      expect(onCompleted).toHaveBeenCalledTimes(1);
    });
  });
});
