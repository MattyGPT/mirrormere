import { createRef } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as foldersApiModule from '../../api/folders';
import * as inboxApiModule from '../../api/inbox';
import type { InboxItemsResponse } from '../../api/inbox';
import type { AssetSummary } from '../../api/types';
import { CompareSelectedModal } from '../../components/CompareSelectedModal';
import { FoldersView } from '../FoldersView';
import { InboxView } from '../InboxView';
import { TimelineView } from '../TimelineView';

vi.mock('../../api/inbox', async () => {
  const actual = await vi.importActual<typeof import('../../api/inbox')>('../../api/inbox');
  return {
    ...actual,
    getInboxItems: vi.fn(),
  };
});

vi.mock('../../api/folders', async () => {
  const actual = await vi.importActual<typeof import('../../api/folders')>('../../api/folders');
  return {
    ...actual,
    getFolderTree: vi.fn(),
    getFolderAssets: vi.fn(),
  };
});

const mockedGetInboxItems = vi.mocked(inboxApiModule.getInboxItems);
const mockedGetFolderTree = vi.mocked(foldersApiModule.getFolderTree);
const mockedGetFolderAssets = vi.mocked(foldersApiModule.getFolderAssets);

function makeAsset(
  overrides: Partial<AssetSummary> & { id: number; filename: string },
): AssetSummary {
  return {
    library_id: 2,
    rel_path: overrides.filename,
    media_type: 'photo',
    width: 4032,
    height: 3024,
    aspect_ratio: 1.33,
    captured_at: '2026-12-20T15:45:03Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle, WA',
    scene_summary: 'Winter walk at the park',
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${overrides.id}/micro_320`,
    grid_url: `/media/proxy/${overrides.id}/grid_640`,
    sharpness_score: 0.8,
    ...overrides,
  };
}

const SHOT_A = makeAsset({
  id: 701,
  filename: 'PXL_154501.jpg',
  captured_at: '2026-12-20T15:45:01Z',
  sharpness_score: 0.72,
  rating: 3,
});
const SHOT_B = makeAsset({
  id: 702,
  filename: 'PXL_154502.jpg',
  captured_at: '2026-12-20T15:45:02Z',
  sharpness_score: 0.96,
  rating: 5,
  flag: 'pick',
});
const SHOT_C = makeAsset({
  id: 703,
  filename: 'PXL_154503.jpg',
  captured_at: '2026-12-20T15:45:03Z',
  sharpness_score: 0.81,
});
const SHOT_D = makeAsset({
  id: 704,
  filename: 'PXL_182010.jpg',
  captured_at: '2026-12-21T18:20:10Z',
  sharpness_score: 0.65,
  width: 3000,
  height: 2000,
});

function makeInboxResponse(multiGroup = false): InboxItemsResponse {
  const group1Items = [SHOT_A, SHOT_B, SHOT_C].map((asset) => ({
    asset,
    library_id: 2,
    rel_path: asset.filename,
    people_names: ['Alex'],
    location_label: 'Seattle, WA',
    vlm_tags: ['portrait'],
    has_edits: false,
    has_variants: false,
    duplicate_in_main: null,
  }));

  const groups = [
    {
      group_id: '2026-12-20_0',
      title: 'Dec 20, 2026 · Seattle',
      date_label: '2026-12-20',
      location_label: 'Seattle, WA',
      people_names: ['Alex'],
      item_count: group1Items.length,
      items: group1Items,
    },
  ];

  if (multiGroup) {
    groups.push({
      group_id: '2026-12-21_0',
      title: 'Dec 21, 2026 · Tacoma',
      date_label: '2026-12-21',
      location_label: 'Tacoma, WA',
      people_names: [],
      item_count: 1,
      items: [
        {
          asset: SHOT_D,
          library_id: 2,
          rel_path: SHOT_D.filename,
          people_names: [],
          location_label: 'Tacoma, WA',
          vlm_tags: ['sunset'],
          has_edits: false,
          has_variants: false,
          duplicate_in_main: null,
        },
      ],
    });
  }

  const total = groups.reduce((acc, g) => acc + g.item_count, 0);
  return {
    inbox_libraries: [
      {
        id: 2,
        name: 'Camera Uploads',
        root_path: '/sync/camera',
        role: 'inbox',
        asset_count: total,
        indexed_count: total,
      },
    ],
    main_libraries: [
      {
        id: 1,
        name: 'Main Photos',
        root_path: '/catalog/photos',
        role: 'main',
        asset_count: 500,
        indexed_count: 500,
      },
    ],
    groups,
    total_items: total,
    indexed_summary: {
      total,
      thumbs_done: total,
      exif_done: total,
      faces_done: total,
      vlm_done: total,
      duplicates_in_main: 0,
    },
    has_more: false,
    next_offset: null,
  };
}

describe('CompareSelectedModal & Multi-View Compare Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('opens CompareSelectedModal from Inbox floating bar, shows Sharpest badge, toggles Fit/100% zoom, stages individual Trash, and Keep This & Trash Others', async () => {
    mockedGetInboxItems.mockResolvedValue(makeInboxResponse(false));
    const onOpenAsset = vi.fn();
    const onOpenCloudApproval = vi.fn();

    render(
      <InboxView onOpenAsset={onOpenAsset} onOpenCloudApproval={onOpenCloudApproval} />,
    );

    await screen.findByTestId('inbox-tile-701');

    // Clicking anywhere on image selects photos; Compare appears only when >= 2 selected
    fireEvent.click(screen.getByTestId('inbox-select-surface-701'));
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('1 selected');
    expect(screen.queryByTestId('inbox-compare-selected-btn')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('inbox-select-surface-702'));
    fireEvent.click(screen.getByTestId('inbox-select-surface-703'));
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('3 selected');

    // Open CompareSelectedModal from floating Inbox selection bar
    fireEvent.click(screen.getByTestId('inbox-compare-selected-btn'));
    const modal = await screen.findByTestId('compare-selected-modal');

    // 3 photos use grid-cols-3
    const grid = within(modal).getByTestId('compare-grid');
    expect(grid.className).toContain('grid-cols-3');

    // High-res loupe_2560 previews with grid_640 fallback on error
    const img701 = within(modal).getByTestId('compare-img-701');
    expect(img701).toHaveAttribute('src', '/media/proxy/701/loupe_2560');
    fireEvent.error(img701);
    expect(img701).toHaveAttribute('src', '/media/proxy/701/grid_640');

    // Sharpest badge highlights SHOT_B (0.96) and not SHOT_A (0.72) or SHOT_C (0.81)
    expect(within(modal).getByTestId('compare-sharpest-badge-702')).toHaveTextContent('Sharpest');
    expect(within(modal).queryByTestId('compare-sharpest-badge-701')).not.toBeInTheDocument();
    expect(within(modal).queryByTestId('compare-sharpest-badge-703')).not.toBeInTheDocument();

    // Local metadata badges: filename, sharpness, dimensions, capture time HH:MM:SS, rating
    expect(within(modal).getByTestId('compare-filename-702')).toHaveTextContent('PXL_154502.jpg');
    expect(within(modal).getByTestId('compare-sharpness-702')).toHaveTextContent('Sharpness 0.96');
    expect(within(modal).getByTestId('compare-dimensions-702')).toHaveTextContent('4032×3024');
    expect(within(modal).getByTestId('compare-time-702')).toHaveTextContent('15:45:02');
    expect(within(modal).getByTestId('compare-rating-702')).toHaveTextContent('5');

    // Synchronized Fit / 100% Zoom toggle
    expect(grid).toHaveAttribute('data-zoom-mode', 'fit');
    fireEvent.click(within(modal).getByTestId('compare-zoom-100-btn'));
    expect(grid).toHaveAttribute('data-zoom-mode', '100%');
    expect(within(modal).getByTestId('compare-img-702')).toHaveAttribute('data-zoom-mode', '100%');
    fireEvent.click(within(modal).getByTestId('compare-zoom-fit-btn'));
    expect(grid).toHaveAttribute('data-zoom-mode', 'fit');

    // Individual Stage for Trash toggles 1 photo (keep 2 of 3, trash 1)
    fireEvent.click(within(modal).getByTestId('compare-stage-trash-701'));
    expect(within(modal).getByTestId('compare-trashed-badge-701')).toHaveTextContent(
      'Staged for Trash',
    );
    expect(within(modal).getByTestId('compare-stage-trash-701')).toHaveTextContent('Undo Trash');
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('1 Staged for Trash');

    // Keep This & Trash Others on SHOT_B stages SHOT_A + SHOT_C for Trash, clears selection, closes modal, shows toast
    fireEvent.click(within(modal).getByTestId('compare-keep-trash-others-702'));

    expect(screen.queryByTestId('compare-selected-modal')).not.toBeInTheDocument();
    expect(screen.queryByTestId('inbox-selection-toolbar')).not.toBeInTheDocument();
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('2 Staged for Trash');
    expect(screen.getByTestId('staged-trash-pill-701')).toBeInTheDocument();
    expect(screen.getByTestId('staged-trash-pill-703')).toBeInTheDocument();
    expect(screen.queryByTestId('staged-trash-pill-702')).not.toBeInTheDocument();
    expect(screen.getByTestId('inbox-toast')).toHaveTextContent(
      /Kept PXL_154502\.jpg & staged 2 other photos for Trash/i,
    );
  });

  it('launches Ask AI to Pick Best and Synthesize Best Take from CompareSelectedModal header inside InboxView', async () => {
    mockedGetInboxItems.mockResolvedValue(makeInboxResponse(false));
    const onOpenCloudApproval = vi.fn();

    render(<InboxView onOpenAsset={vi.fn()} onOpenCloudApproval={onOpenCloudApproval} />);
    await screen.findByTestId('inbox-tile-701');

    fireEvent.click(screen.getByTestId('inbox-select-surface-701'));
    fireEvent.click(screen.getByTestId('inbox-select-surface-702'));
    fireEvent.click(screen.getByTestId('inbox-compare-selected-btn'));

    const modal = await screen.findByTestId('compare-selected-modal');
    expect(within(modal).getByTestId('compare-grid').className).toContain('grid-cols-2');

    // Ask AI to Pick Best closes Compare modal and triggers cloud_burst_score
    fireEvent.click(within(modal).getByTestId('compare-ask-ai-best-btn'));
    expect(screen.queryByTestId('compare-selected-modal')).not.toBeInTheDocument();
    expect(onOpenCloudApproval).toHaveBeenCalledTimes(1);
    expect(onOpenCloudApproval.mock.calls[0]![0]).toMatchObject({
      operationType: 'cloud_burst_score',
      assets: [SHOT_A, SHOT_B],
      bestShotContext: expect.objectContaining({ source: 'inbox' }),
    });

    // Re-open Compare and trigger Synthesize Best Take -> launches cloud_synthesize_best
    fireEvent.click(screen.getByTestId('inbox-compare-selected-btn'));
    const modal2 = await screen.findByTestId('compare-selected-modal');
    fireEvent.click(within(modal2).getByTestId('compare-synthesize-best-btn'));
    expect(screen.queryByTestId('compare-selected-modal')).not.toBeInTheDocument();
    expect(onOpenCloudApproval).toHaveBeenCalledTimes(2);
    expect(onOpenCloudApproval.mock.calls[1]![0]).toMatchObject({
      operationType: 'cloud_synthesize_best',
      assets: [SHOT_A, SHOT_B],
      baseAssetId: 701,
      syncExecute: true,
    });
  });

  it('shows multi-group selection warning ("across 2 groups") in Inbox floating bar and opens full size without toggling selection', async () => {
    mockedGetInboxItems.mockResolvedValue(makeInboxResponse(true));
    const onOpenAsset = vi.fn();

    render(<InboxView onOpenAsset={onOpenAsset} />);
    await screen.findByTestId('inbox-tile-704');

    // Select 2 photos in group 1 and 1 photo in group 2
    fireEvent.click(screen.getByTestId('inbox-select-surface-701'));
    fireEvent.click(screen.getByTestId('inbox-select-surface-702'));
    expect(screen.getByTestId('inbox-selection-count')).toHaveTextContent('2 selected');
    expect(screen.getByTestId('inbox-selection-count').textContent).not.toContain('across');

    fireEvent.click(screen.getByTestId('inbox-select-surface-704'));
    expect(screen.getByTestId('inbox-selection-count')).toHaveTextContent(
      '3 selected across 2 groups',
    );

    // Clicking "Open Full Size" pill opens Loupe without altering selection
    fireEvent.click(screen.getByTestId('inbox-open-asset-703'));
    expect(onOpenAsset).toHaveBeenCalledTimes(1);
    expect(onOpenAsset.mock.calls[0]![0]).toEqual(SHOT_C);
    expect(screen.getByTestId('inbox-selection-count')).toHaveTextContent(
      '3 selected across 2 groups',
    );
  });

  it('supports library mode actions (Keep This One, Pick This & Reject Others, Reject, Open in Loupe, Escape close)', async () => {
    const onClose = vi.fn();
    const onOpenAsset = vi.fn();
    const onPickWinner = vi.fn();
    const onRejectAsset = vi.fn();

    render(
      <CompareSelectedModal
        isOpen={true}
        assets={[SHOT_A, SHOT_B, SHOT_C, SHOT_D]}
        mode="library"
        onClose={onClose}
        onOpenAsset={onOpenAsset}
        onPickWinner={onPickWinner}
        onRejectAsset={onRejectAsset}
      />,
    );

    const modal = screen.getByTestId('compare-selected-modal');
    // 4 photos use grid-cols-2 lg:grid-cols-3
    expect(within(modal).getByTestId('compare-grid').className).toContain('grid-cols-2');
    expect(within(modal).getByTestId('compare-grid').className).toContain('lg:grid-cols-3');

    // Keep This One
    fireEvent.click(within(modal).getByTestId('compare-keep-one-702'));
    await waitFor(() => {
      expect(onPickWinner).toHaveBeenCalledWith(702, [701, 703, 704], false);
    });

    // Pick This & Reject Others
    fireEvent.click(within(modal).getByTestId('compare-pick-reject-others-702'));
    await waitFor(() => {
      expect(onPickWinner).toHaveBeenCalledWith(702, [701, 703, 704], true);
    });

    // Individual Reject
    fireEvent.click(within(modal).getByTestId('compare-reject-704'));
    await waitFor(() => {
      expect(onRejectAsset).toHaveBeenCalledWith(704);
    });

    // Open in Loupe
    fireEvent.click(within(modal).getByTestId('compare-open-loupe-703'));
    expect(onOpenAsset).toHaveBeenCalledWith(SHOT_C, [SHOT_A, SHOT_B, SHOT_C, SHOT_D]);
    expect(onClose).toHaveBeenCalledTimes(1);

    // Escape closes modal
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('shows Compare button in TimelineView and FoldersView Bulk Action Bars for 2-12 selected photos', async () => {
    // --- TimelineView ---
    const timelineCompareSpy = vi.fn();
    const { unmount: unmountTimeline } = render(
      <TimelineView
        assets={[SHOT_A, SHOT_B, SHOT_C]}
        totalCount={3}
        loading={false}
        loadingMore={false}
        hasMore={false}
        selectedIndex={0}
        columns={4}
        onColumnsChange={vi.fn()}
        onSelectIndex={vi.fn()}
        onOpenAsset={vi.fn()}
        onLoadMore={vi.fn()}
        filters={{ quickFilter: 'all', q: '', libraryId: null, year: null, month: null }}
        onFiltersChange={vi.fn()}
        buckets={[]}
        libraries={[
          {
            id: 1,
            name: 'Main',
            root_path: '/photos',
            is_available: true,
            is_read_only: true,
            allow_in_place_xmp: false,
            last_scan_at: null,
            asset_count: 3,
            created_at: '2026-01-01T00:00:00Z',
          },
        ]}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        onCompareAssets={timelineCompareSpy}
      />,
    );

    fireEvent.click(screen.getByTestId('tile-select-701'));
    expect(screen.queryByTestId('timeline-compare-btn')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('tile-select-702'));
    fireEvent.click(screen.getByTestId('timeline-compare-btn'));
    expect(timelineCompareSpy).toHaveBeenCalledTimes(1);
    expect(timelineCompareSpy).toHaveBeenCalledWith([SHOT_A, SHOT_B]);
    unmountTimeline();

    // --- FoldersView ---
    mockedGetFolderTree.mockResolvedValue({
      libraries: [
        {
          library_id: 1,
          library_name: 'Main Photos',
          root_path: '/photos',
          direct_count: 3,
          total_count: 3,
          cover_asset_id: 701,
          children: [],
        },
      ],
    });
    mockedGetFolderAssets.mockResolvedValue({
      items: [SHOT_A, SHOT_B, SHOT_C],
      total: 3,
      has_more: false,
      next_offset: null,
    });

    const foldersCompareSpy = vi.fn();
    render(<FoldersView onCompareAssets={foldersCompareSpy} />);

    await screen.findByTestId('folder-tile-select-701');
    fireEvent.click(screen.getByTestId('folder-tile-select-701'));
    expect(screen.queryByTestId('folders-compare-btn')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('folder-tile-select-703'));
    fireEvent.click(screen.getByTestId('folders-compare-btn'));
    expect(foldersCompareSpy).toHaveBeenCalledTimes(1);
    expect(foldersCompareSpy).toHaveBeenCalledWith([SHOT_A, SHOT_C]);
  });
});
