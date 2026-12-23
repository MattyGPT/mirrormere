import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetSummary,
  BurstGroupDetail,
  CloudEstimateResponse,
  DuplicateGroupOut,
} from '../../api/types';
import { DuplicatesView } from '../DuplicatesView';
import { LoupeView } from '../LoupeView';

const BASE_MEMBER: AssetSummary = {
  id: 501,
  library_id: 1,
  rel_path: '2025/Family/GROUP_01.JPG',
  filename: 'GROUP_01.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2025-07-04T18:00:00Z',
  rating: 4,
  flag: 'none',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Seattle',
  scene_summary: 'Family portrait outdoors',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/501.webp',
  grid_url: '/media/grid/501.webp',
  sharpness_score: 0.91,
  file_size: 5_200_000,
};

function makeThreePhotoGroup(overrides: Partial<DuplicateGroupOut> = {}): DuplicateGroupOut {
  return {
    group_key: 'grp-family-1',
    group_type: 'near',
    min_distance: 2,
    recommended_best_id: 501,
    pair_ids: [81, 82],
    existing_synthesized_variants: [],
    members: [
      {
        ...BASE_MEMBER,
        id: 501,
        filename: 'GROUP_01.JPG',
        sharpness_score: 0.91,
        face_count: 3,
        is_recommended: true,
        recommended_reason: 'Sharpest photo with highest resolution',
      },
      {
        ...BASE_MEMBER,
        id: 502,
        filename: 'GROUP_02.JPG',
        micro_url: '/media/micro/502.webp',
        grid_url: '/media/grid/502.webp',
        sharpness_score: 0.62,
        file_size: 4_800_000,
        face_count: 3,
        is_recommended: false,
        recommended_reason: null,
      },
      {
        ...BASE_MEMBER,
        id: 503,
        filename: 'GROUP_03.JPG',
        micro_url: '/media/micro/503.webp',
        grid_url: '/media/grid/503.webp',
        sharpness_score: 0.35,
        file_size: 4_100_000,
        face_count: 2,
        is_recommended: false,
        recommended_reason: null,
      },
    ],
    ...overrides,
  };
}

function makeSynthesizeEstimate(
  overrides: Partial<CloudEstimateResponse> = {},
): CloudEstimateResponse {
  return {
    operation_type: 'cloud_synthesize_best',
    model_id: 'gemini-nano-banana-3',
    asset_count: 3,
    asset_ids: [501, 502, 503],
    proxy_tier: 'cloud_edit_2560',
    max_proxy_long_edge: 2560,
    estimated_payload_mb: 0.96,
    estimated_input_tokens: 3900,
    estimated_output_tokens: 1200,
    estimated_cost_usd: 0.0564,
    monthly_spent_usd: 1.5,
    monthly_budget_usd: 25.0,
    remaining_budget_usd: 23.5,
    would_exceed_budget: false,
    offline_mode: false,
    api_key_configured: true,
    exif_stripped: true,
    pricing_note: 'Nano Banana 3 (2K composite)',
    ...overrides,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Best Take Photo Synthesis & Multi-Photo Duplicate Groups', () => {
  it('renders multi-photo duplicate groups, quality pills, Scan for Duplicates, and 1-click Keep This One', async () => {
    const group = makeThreePhotoGroup();
    const getGroupsSpy = vi
      .spyOn(apiClient, 'getDuplicateGroups')
      .mockResolvedValue({ items: [group], total_count: 1 });
    const recomputeSpy = vi
      .spyOn(apiClient, 'recomputeBursts')
      .mockResolvedValue({ status: 'completed' });
    const pickBestSpy = vi.spyOn(apiClient, 'pickBestInDuplicateGroup').mockResolvedValue({
      best_asset_id: 502,
      hidden_asset_ids: [501, 503],
      resolved_pair_count: 2,
    });

    render(<DuplicatesView />);

    expect(screen.getByText('Similar & Duplicate Photos')).toBeInTheDocument();
    expect(
      screen.getByText(/Originals on disk are never deleted or modified/i),
    ).toBeInTheDocument();

    const groupCard = await screen.findByTestId('duplicate-group-grp-family-1');
    expect(within(groupCard).getByText('3 photos')).toBeInTheDocument();
    expect(within(groupCard).getByText('Recommended Best')).toBeInTheDocument();
    expect(within(groupCard).getByText('Sharp (0.91)')).toBeInTheDocument();
    expect(within(groupCard).getAllByText('3 faces').length).toBe(2);

    // Trigger Scan for Duplicates -> POST /api/bursts/recompute?sync=true
    fireEvent.click(screen.getByRole('button', { name: /Scan for Duplicates/i }));
    await waitFor(() => {
      expect(recomputeSpy).toHaveBeenCalledWith({ sync: true });
      expect(getGroupsSpy).toHaveBeenCalledTimes(2);
    });

    // Click 1-click "Keep This One" on photo #502
    const member502 = within(groupCard).getByTestId('duplicate-member-502');
    fireEvent.click(within(member502).getByRole('button', { name: /Keep This One/i }));

    await waitFor(() => {
      expect(pickBestSpy).toHaveBeenCalledWith({
        asset_ids: [501, 502, 503],
        best_asset_id: 502,
        hide_others: true,
        mark_pick: true,
      });
      expect(screen.queryByTestId('duplicate-group-grp-family-1')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('duplicates-status-notice')).toHaveTextContent(
      /Kept GROUP_02\.JPG as Pick and hid 2 redundant copies/i,
    );
  });

  it('opens CloudApprovalModal for cloud_synthesize_best, executes sync synthesis, and renders BeforeAfterSlider preview', async () => {
    const group = makeThreePhotoGroup();
    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({ items: [group], total_count: 1 });
    const estSpy = vi
      .spyOn(apiClient, 'estimateCloud')
      .mockResolvedValue(makeSynthesizeEstimate());
    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 91,
      job_id: 702,
      status: 'consumed',
      expires_at: '2026-12-19T02:30:00Z',
      estimated_cost_usd: 0.0564,
      model_id: 'gemini-nano-banana-3',
      proxy_tier: 'cloud_edit_2560',
      max_proxy_long_edge: 2560,
      variant_id: 404,
      variant_url: '/media/variant/404',
    });
    const pickBestSpy = vi.spyOn(apiClient, 'pickBestInDuplicateGroup').mockResolvedValue({
      best_asset_id: 501,
      hidden_asset_ids: [502, 503],
      resolved_pair_count: 2,
    });
    const openLoupeSpy = vi.fn();

    render(<DuplicatesView onOpenLoupeWithAssets={openLoupeSpy} />);

    const groupCard = await screen.findByTestId('duplicate-group-grp-family-1');

    // Enter optional guidance in group bar and launch Best Take synthesis
    const guidanceInput = within(groupCard).getByLabelText('Best Take guidance for grp-family-1');
    fireEvent.change(guidanceInput, {
      target: { value: 'Everyone smiling with eyes open, natural lighting' },
    });

    fireEvent.click(
      within(groupCard).getByRole('button', { name: /Synthesize Best Photo \(Best Take\)/i }),
    );

    const modal = await screen.findByTestId('cloud-approval-modal');
    expect(
      within(modal).getByRole('heading', { name: /Synthesize Best Photo \(Best Take\)/i }),
    ).toBeInTheDocument();
    expect(modal).toHaveTextContent(
      /Combines the sharpest details, open eyes, and best expressions/i,
    );
    expect(within(modal).getByTestId('cloud-privacy-badge')).toHaveTextContent(
      /Resized preview only · GPS & camera info stripped/i,
    );
    expect(await within(modal).findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0564');

    // Defaults to 4K while keeping 1K, 2K, 4K selectable
    const resSelect = within(modal).getByLabelText('Output resolution') as HTMLSelectElement;
    expect(resSelect.value).toBe('4K');
    expect(Array.from(resSelect.options).map((o) => o.value)).toEqual(['1K', '2K', '4K']);
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_synthesize_best',
          asset_ids: [501, 502, 503],
          base_asset_id: 501,
          output_resolution: '4K',
        }),
      );
    });

    // Switching to 2K and back to 4K re-estimates cleanly
    fireEvent.change(resSelect, { target: { value: '2K' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_synthesize_best',
          output_resolution: '2K',
        }),
      );
    });

    fireEvent.change(resSelect, { target: { value: '4K' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_synthesize_best',
          asset_ids: [501, 502, 503],
          base_asset_id: 501,
          output_resolution: '4K',
        }),
      );
    });

    fireEvent.click(within(modal).getByRole('button', { name: /Approve & Send to Cloud/i }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_synthesize_best',
          asset_ids: [501, 502, 503],
          base_asset_id: 501,
          instruction: 'Everyone smiling with eyes open, natural lighting',
          output_resolution: '4K',
          user_confirmed: true,
          sync_execute: true,
        }),
      );
    });

    expect(await within(modal).findByTestId('cloud-approval-success')).toHaveTextContent(
      /Synthesized Best Photo ready/i,
    );

    // Close modal and verify inline BeforeAfterSlider preview rendered in group card
    fireEvent.click(within(modal).getByRole('button', { name: /^Done$/i }));

    const preview = await screen.findByTestId('synthesized-preview-grp-family-1');
    expect(within(preview).getByTestId('before-after-slider')).toBeInTheDocument();
    expect(within(preview).getByText('Base Original')).toBeInTheDocument();
    expect(within(preview).getByText('Synthesized Best Photo')).toBeInTheDocument();

    // Verify "Open in Viewer" opens Loupe with group members
    fireEvent.click(within(preview).getByRole('button', { name: /Open in Viewer/i }));
    expect(openLoupeSpy).toHaveBeenCalledWith(group.members, 0);

    // Verify "Keep Synthesized & Hide Redundant Copies" calls pickBestInDuplicateGroup
    fireEvent.click(
      within(preview).getByRole('button', {
        name: /Keep Synthesized & Hide Redundant Copies/i,
      }),
    );
    await waitFor(() => {
      expect(pickBestSpy).toHaveBeenCalledWith({
        asset_ids: [501, 502, 503],
        best_asset_id: 501,
        hide_others: true,
        mark_pick: true,
      });
    });
  });

  it('LoupeView Burst Filmstrip includes Synthesize Best (Best Take) action', async () => {
    const burstDetail: BurstGroupDetail = {
      group: {
        id: 14,
        best_asset_id: 501,
        frame_count: 2,
        captured_start_utc: '2025-07-04T18:00:00Z',
        captured_end_utc: '2025-07-04T18:00:01Z',
      },
      frames: [
        { ...BASE_MEMBER, id: 501, burst_group_id: 14, is_best: true },
        {
          ...BASE_MEMBER,
          id: 502,
          filename: 'GROUP_02.JPG',
          burst_group_id: 14,
          is_best: false,
        },
      ],
    };

    const openCloudSpy = vi.fn();

    render(
      <LoupeView
        summary={{ ...BASE_MEMBER, burst_group_id: 14 }}
        detail={null}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={false}
        playToggleSeq={0}
        burstDetail={burstDetail}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
        onOpenCloudApproval={openCloudSpy}
      />,
    );

    const synthBtn = await screen.findByTestId('burst-synthesize-best-btn');
    expect(synthBtn).toHaveTextContent('Synthesize Best (Best Take)');
    fireEvent.click(synthBtn);

    expect(openCloudSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        operationType: 'cloud_synthesize_best',
        baseAssetId: 501,
        burstGroupId: 14,
        syncExecute: true,
      }),
    );
  });
});
