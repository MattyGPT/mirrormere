import { createRef } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as foldersApiModule from '../../api/folders';
import * as inboxApiModule from '../../api/inbox';
import type {
  AssetDetail,
  AssetSummary,
  BurstGroupDetail,
  CloudApprovalResultResponse,
} from '../../api/types';
import { BestShotReviewModal } from '../../components/BestShotReviewModal';
import type { CloudApprovalLaunch } from '../../components/CloudApprovalModal';
import { FoldersView } from '../FoldersView';
import { InboxView } from '../InboxView';
import { LoupeView } from '../LoupeView';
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
    library_id: 1,
    rel_path: overrides.filename,
    media_type: 'photo',
    width: 4032,
    height: 3024,
    aspect_ratio: 1.33,
    captured_at: '2025-12-20T15:45:03Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle, WA',
    scene_summary: 'Holiday portrait with Santa',
    blurhash_or_color: '#222638',
    micro_url: `/media/proxy/${overrides.id}/micro_320`,
    grid_url: `/media/proxy/${overrides.id}/grid_640`,
    sharpness_score: 0.85,
    ...overrides,
  };
}

const SHOT_1 = makeAsset({
  id: 301,
  filename: 'PXL_154503.jpg',
  captured_at: '2025-12-20T15:45:03.000Z',
  sharpness_score: 0.72,
  burst_group_id: 42,
  burst_count: 3,
});
const SHOT_2 = makeAsset({
  id: 302,
  filename: 'PXL_154504.jpg',
  captured_at: '2025-12-20T15:45:03.500Z',
  sharpness_score: 0.88,
  burst_group_id: 42,
  burst_count: 3,
});
const SHOT_3 = makeAsset({
  id: 303,
  filename: 'PXL_154505.jpg',
  captured_at: '2025-12-20T15:45:04.460Z',
  sharpness_score: 0.94,
  burst_group_id: 42,
  burst_count: 3,
});

const DETAIL_1: AssetDetail = {
  ...SHOT_1,
  loupe_url: '/media/proxy/301/loupe_2560',
  original_url: '/media/original/301',
  live_video_url: null,
  byte_size: 2_500_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
};

describe('BestShotReviewModal & Pick Best Shot UX', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('polls approval result -> renders AI Pick winner banner, rationale, side-by-side strip, click-to-inspect, and Pick Winner & Reject Others', async () => {
    const getResultSpy = vi
      .spyOn(apiClient, 'getCloudApprovalResult')
      .mockResolvedValueOnce({
        approval_id: 77,
        operation_type: 'cloud_burst_score',
        status: 'running',
        error: null,
        result: null,
      } satisfies CloudApprovalResultResponse)
      .mockResolvedValue({
        approval_id: 77,
        operation_type: 'cloud_burst_score',
        status: 'succeeded',
        error: null,
        result: {
          best_asset_id: 303,
          rationale:
            'PXL_154505.jpg has the cleanest framing after the passerby stepped out of frame, with sharp focus on both faces.',
          ranking: [
            { asset_id: 303, score: 9.5, notes: 'Clean framing and crisp eyes' },
            { asset_id: 302, score: 7.9, notes: 'Passerby walking along left edge' },
            { asset_id: 301, score: 6.4, notes: 'Slightly soft motion blur' },
          ],
          asset_ids: [301, 302, 303],
          model_id: 'gpt-4.1',
          provider: 'openai_compat',
          burst_group_id: null,
        },
      } satisfies CloudApprovalResultResponse);

    const patchAssetSpy = vi
      .spyOn(apiClient, 'patchAsset')
      .mockImplementation(async (id, patch) => ({
        ...DETAIL_1,
        id,
        flag: patch.flag ?? 'none',
      }));

    const onResultReady = vi.fn();
    const onOpenWinnerInLoupe = vi.fn();
    const onAssetsPatched = vi.fn();
    const onStageOthersForTrash = vi.fn();
    const onSynthesizeBest = vi.fn();
    const onClose = vi.fn();

    render(
      <BestShotReviewModal
        open={true}
        approvalId={77}
        assets={[SHOT_1, SHOT_2, SHOT_3]}
        sourceContext="inbox"
        pollIntervalMs={250}
        onClose={onClose}
        onResultReady={onResultReady}
        onOpenWinnerInLoupe={onOpenWinnerInLoupe}
        onAssetsPatched={onAssetsPatched}
        onStageOthersForTrash={onStageOthersForTrash}
        onSynthesizeBest={onSynthesizeBest}
      />,
    );

    // 1. Initially shows Analyzing spinner while polling
    expect(screen.getByTestId('best-shot-analyzing')).toHaveTextContent(/Analyzing 3 shots with AI/i);

    // 2. Transitions automatically to AI Pick Winner Banner & rationale once succeeded
    const rationale = await screen.findByTestId('best-shot-rationale');
    expect(rationale).toHaveTextContent(/passerby stepped out of frame/i);
    expect(screen.getByTestId('best-shot-winner-badge')).toHaveTextContent('AI Pick');
    expect(screen.getByTestId('best-shot-inspected-filename')).toHaveTextContent('PXL_154505.jpg');
    expect(onResultReady).toHaveBeenCalledTimes(1);
    expect(getResultSpy).toHaveBeenCalledWith(77);

    // 3. Side-by-side comparison strip displays all 3 shots and supports click-to-inspect
    const strip = screen.getByTestId('best-shot-comparison-strip');
    expect(within(strip).getByTestId('best-shot-card-303')).toHaveTextContent('Winner');
    expect(within(strip).getByTestId('best-shot-card-302')).toHaveTextContent('PXL_154504.jpg');
    expect(within(strip).getByTestId('best-shot-card-301')).toHaveTextContent('PXL_154503.jpg');

    fireEvent.click(within(strip).getByTestId('best-shot-card-302'));
    expect(screen.getByTestId('best-shot-inspected-filename')).toHaveTextContent('PXL_154504.jpg');
    expect(screen.getByTestId('best-shot-frame-note')).toHaveTextContent(/Passerby walking/i);

    // 4. 1-Click "Pick Winner & Reject Others" patches winner=pick and others=reject
    fireEvent.click(screen.getByTestId('best-shot-pick-and-reject-btn'));
    await waitFor(() => {
      expect(patchAssetSpy).toHaveBeenCalledWith(303, { flag: 'pick' });
      expect(patchAssetSpy).toHaveBeenCalledWith(302, { flag: 'reject' });
      expect(patchAssetSpy).toHaveBeenCalledWith(301, { flag: 'reject' });
    });
    expect(onAssetsPatched).toHaveBeenCalledWith([303], { flag: 'pick' });
    expect(onAssetsPatched).toHaveBeenCalledWith([302, 301], { flag: 'reject' });
    expect(screen.getByTestId('best-shot-action-feedback')).toHaveTextContent(
      /Picked PXL_154505.jpg & rejected 2 other shots/i,
    );

    // 5. Inbox-specific "Stage Others for Trash" stages non-winners
    fireEvent.click(screen.getByTestId('best-shot-stage-trash-btn'));
    await waitFor(() => {
      expect(onStageOthersForTrash).toHaveBeenCalledWith([302, 301], 303);
    });

    // 6. "Open Winner in Loupe" jumps straight to winner
    fireEvent.click(screen.getByTestId('best-shot-open-loupe-btn'));
    expect(onOpenWinnerInLoupe).toHaveBeenCalledWith(SHOT_3, [SHOT_3, SHOT_2, SHOT_1]);
  });

  it('LoupeView shows clickable "AI Pick · Why?" pill when burst has gemini_rationale and opens BestShotReviewModal', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 301,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
      active_cloud_jobs: [],
    });
    vi.spyOn(apiClient, 'getAssetFaces').mockResolvedValue({ faces: [] });

    const burstWithRationale: BurstGroupDetail = {
      group: {
        id: 42,
        best_asset_id: 302,
        frame_count: 2,
        captured_start_utc: '2025-12-20T15:45:03Z',
        captured_end_utc: '2025-12-20T15:45:04Z',
        selection_source: 'gemini_burst_score',
        gemini_rationale:
          'PXL_154504.jpg has open eyes and balanced lighting compared to frame 1.',
      },
      frames: [
        { ...SHOT_1, is_best: false },
        { ...SHOT_2, is_best: true },
      ],
    };

    render(
      <LoupeView
        summary={SHOT_1}
        detail={DETAIL_1}
        loadingDetail={false}
        index={0}
        totalCount={2}
        hasPrev={false}
        hasNext={true}
        inspectorOpen={false}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
        burstDetail={burstWithRationale}
        cloudProvider="openai_compat"
        onOpenCloudApproval={vi.fn()}
      />,
    );

    const whyPill = screen.getByTestId('burst-ai-rationale-pill');
    expect(whyPill).toHaveTextContent('AI Pick · Why?');

    fireEvent.click(whyPill);
    const modal = await screen.findByTestId('best-shot-review-modal');
    expect(within(modal).getByTestId('best-shot-rationale')).toHaveTextContent(
      /open eyes and balanced lighting/i,
    );
    expect(within(modal).getByTestId('best-shot-inspected-filename')).toHaveTextContent(
      'PXL_154504.jpg',
    );
  });

  it('LoupeView refreshes burst strip live and opens BestShotReviewModal after approving Pick Best Shot', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 301,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
      active_cloud_jobs: [],
    });
    vi.spyOn(apiClient, 'getAssetFaces').mockResolvedValue({ faces: [] });
    vi.spyOn(apiClient, 'getCloudApprovalResult').mockResolvedValue({
      approval_id: 91,
      operation_type: 'cloud_burst_score',
      status: 'succeeded',
      error: null,
      result: {
        best_asset_id: 302,
        rationale: 'Sharper smiles and zero motion blur on frame 2.',
        ranking: [],
        asset_ids: [301, 302],
        model_id: 'gpt-4.1',
        provider: 'openai_compat',
        burst_group_id: 42,
      },
    });
    const getBurstSpy = vi.spyOn(apiClient, 'getBurstGroup').mockResolvedValue({
      group: {
        id: 42,
        best_asset_id: 302,
        frame_count: 2,
        captured_start_utc: '2025-12-20T15:45:03Z',
        captured_end_utc: '2025-12-20T15:45:04Z',
        selection_source: 'gemini_burst_score',
        gemini_rationale: 'Sharper smiles and zero motion blur on frame 2.',
      },
      frames: [
        { ...SHOT_1, is_best: false },
        { ...SHOT_2, is_best: true },
      ],
    });

    const initialBurst: BurstGroupDetail = {
      group: {
        id: 42,
        best_asset_id: 301,
        frame_count: 2,
        captured_start_utc: '2025-12-20T15:45:03Z',
        captured_end_utc: '2025-12-20T15:45:04Z',
        selection_source: 'auto_sharpness',
        gemini_rationale: null,
      },
      frames: [
        { ...SHOT_1, is_best: true },
        { ...SHOT_2, is_best: false },
      ],
    };

    const onOpenCloudApproval = vi.fn((launch: CloudApprovalLaunch) => {
      launch.onCompleted?.({
        approval_id: 91,
        job_id: 500,
        status: 'approved',
        expires_at: '2026-01-01T00:00:00Z',
        estimated_cost_usd: 0.002,
        model_id: 'gpt-4.1',
        proxy_tier: 'grid_640',
        max_proxy_long_edge: 640,
        provider: 'openai_compat',
        operation_type: 'cloud_burst_score',
        asset_ids: [301, 302],
      });
    });

    render(
      <LoupeView
        summary={SHOT_1}
        detail={DETAIL_1}
        loadingDetail={false}
        index={0}
        totalCount={2}
        hasPrev={false}
        hasNext={true}
        inspectorOpen={false}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
        burstDetail={initialBurst}
        cloudProvider="openai_compat"
        onOpenCloudApproval={onOpenCloudApproval}
      />,
    );

    expect(screen.queryByTestId('burst-ai-rationale-pill')).toBeNull();

    fireEvent.click(screen.getByTestId('burst-pick-best-cloud-btn'));
    expect(onOpenCloudApproval).toHaveBeenCalledTimes(1);

    // BestShotReviewModal opens automatically with the winner rationale
    const modal = await screen.findByTestId('best-shot-review-modal');
    expect(await within(modal).findByTestId('best-shot-rationale')).toHaveTextContent(
      /Sharper smiles and zero motion blur/i,
    );

    // Burst strip refreshes live so crown moves to frame 302 & "AI Pick · Why?" pill appears
    await waitFor(() => {
      expect(getBurstSpy).toHaveBeenCalledWith(42);
      expect(screen.getByTestId('burst-best-crown-302')).toBeInTheDocument();
      expect(screen.getByTestId('burst-ai-rationale-pill')).toBeInTheDocument();
    });
  });

  it('shows Pick Best Shot button on 2+ selected photos in InboxView, TimelineView, and FoldersView', async () => {
    // --- 1. InboxView ---
    mockedGetInboxItems.mockResolvedValue({
      inbox_libraries: [
        {
          id: 2,
          name: 'Camera Uploads',
          root_path: '/sync/camera',
          role: 'inbox',
          asset_count: 3,
          indexed_count: 3,
        },
      ],
      main_libraries: [
        {
          id: 1,
          name: 'Main Photos',
          root_path: '/photos',
          role: 'main',
          asset_count: 100,
          indexed_count: 100,
        },
      ],
      groups: [
        {
          group_id: '2025-12-20_0',
          title: 'Dec 20, 2025 · Seattle',
          date_label: '2025-12-20',
          location_label: 'Seattle, WA',
          people_names: [],
          item_count: 3,
          items: [SHOT_1, SHOT_2, SHOT_3].map((a) => ({
            asset: a,
            library_id: 2,
            rel_path: a.filename,
            people_names: [],
            location_label: 'Seattle, WA',
            vlm_tags: [],
            has_edits: false,
            has_variants: false,
            duplicate_in_main: null,
          })),
        },
      ],
      total_items: 3,
      indexed_summary: {
        total: 3,
        thumbs_done: 3,
        exif_done: 3,
        faces_done: 3,
        vlm_done: 3,
        duplicates_in_main: 0,
      },
      has_more: false,
      next_offset: null,
    });

    const inboxLaunchSpy = vi.fn();
    const { unmount: unmountInbox } = render(
      <InboxView onOpenAsset={vi.fn()} onOpenCloudApproval={inboxLaunchSpy} />,
    );

    await screen.findByTestId('inbox-checkbox-301');
    fireEvent.click(screen.getByTestId('inbox-checkbox-301'));
    expect(screen.queryByTestId('inbox-pick-best-shot-btn')).toBeNull();

    fireEvent.click(screen.getByTestId('inbox-checkbox-302'));
    fireEvent.click(screen.getByTestId('inbox-checkbox-303'));
    const inboxBestBtn = screen.getByTestId('inbox-pick-best-shot-btn');
    fireEvent.click(inboxBestBtn);

    expect(inboxLaunchSpy).toHaveBeenCalledTimes(1);
    expect(inboxLaunchSpy.mock.calls[0]![0]).toMatchObject({
      operationType: 'cloud_burst_score',
      assets: [SHOT_1, SHOT_2, SHOT_3],
      bestShotContext: expect.objectContaining({ source: 'inbox' }),
    });
    unmountInbox();

    // --- 2. TimelineView ---
    const timelineLaunchSpy = vi.fn();
    const { unmount: unmountTimeline } = render(
      <TimelineView
        assets={[SHOT_1, SHOT_2, SHOT_3]}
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
            created_at: '2025-01-01T00:00:00Z',
          },
        ]}
        offlineMode={false}
        searchInputRef={createRef<HTMLInputElement>()}
        onOpenCloudApproval={timelineLaunchSpy}
      />,
    );

    fireEvent.click(screen.getByTestId('tile-select-301'));
    expect(screen.queryByTestId('timeline-pick-best-shot-btn')).toBeNull();

    fireEvent.click(screen.getByTestId('tile-select-303'));
    const timelineBestBtn = screen.getByTestId('timeline-pick-best-shot-btn');
    fireEvent.click(timelineBestBtn);

    expect(timelineLaunchSpy).toHaveBeenCalledTimes(1);
    expect(timelineLaunchSpy.mock.calls[0]![0]).toMatchObject({
      operationType: 'cloud_burst_score',
      assets: [SHOT_1, SHOT_3],
      bestShotContext: expect.objectContaining({ source: 'timeline' }),
    });
    unmountTimeline();

    // --- 3. FoldersView ---
    mockedGetFolderTree.mockResolvedValue({
      libraries: [
        {
          library_id: 1,
          library_name: 'Main Photos',
          root_path: '/photos',
          direct_count: 3,
          total_count: 3,
          cover_asset_id: 301,
          children: [],
        },
      ],
    });
    mockedGetFolderAssets.mockResolvedValue({
      items: [SHOT_1, SHOT_2, SHOT_3],
      total: 3,
      has_more: false,
      next_offset: null,
    });

    const foldersLaunchSpy = vi.fn();
    render(<FoldersView onOpenCloudApproval={foldersLaunchSpy} />);

    await screen.findByTestId('folder-tile-select-301');
    fireEvent.click(screen.getByTestId('folder-tile-select-301'));
    expect(screen.queryByTestId('folders-pick-best-shot-btn')).toBeNull();

    fireEvent.click(screen.getByTestId('folder-tile-select-302'));
    const foldersBestBtn = screen.getByTestId('folders-pick-best-shot-btn');
    fireEvent.click(foldersBestBtn);

    expect(foldersLaunchSpy).toHaveBeenCalledTimes(1);
    expect(foldersLaunchSpy.mock.calls[0]![0]).toMatchObject({
      operationType: 'cloud_burst_score',
      assets: [SHOT_1, SHOT_2],
      bestShotContext: expect.objectContaining({ source: 'folders' }),
    });
  });
});
