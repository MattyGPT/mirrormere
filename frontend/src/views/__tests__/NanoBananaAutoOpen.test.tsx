import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../App';
import { apiClient } from '../../api/client';
import type { AssetDetail, AssetSummary } from '../../api/types';

vi.mock('../../api/events', () => {
  return {
    MirrormereEventBus: class {
      connect() {}
      disconnect() {}
      on() {
        return () => {};
      }
    },
  };
});

function makeAsset(id: number, filename: string): AssetSummary {
  return {
    library_id: 1,
    id,
    rel_path: `2026/${filename}`,
    filename,
    media_type: 'photo',
    width: 4032,
    height: 3024,
    aspect_ratio: 1.33,
    captured_at: '2026-12-20T15:45:03Z',
    rating: 4,
    flag: 'pick',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle, WA',
    scene_summary: 'Family photo by the tree',
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${id}/micro_320`,
    grid_url: `/media/proxy/${id}/grid_640`,
    sharpness_score: 0.9,
  };
}

const SHOT_1 = makeAsset(101, 'FAMILY_01.JPG');
const SHOT_2 = makeAsset(102, 'FAMILY_02.JPG');

const SYNTH_VARIANT = {
  id: 888,
  asset_id: 101,
  variant_type: 'best_take_synthesis',
  model_id: 'gemini-nano-banana-3',
  prompt_text: 'Best expressions',
  source_asset_ids: [101, 102],
  is_active: true,
  variant_url: '/media/variant/888',
  created_at: '2026-12-24T01:30:00Z',
};

const ASSET_DETAIL_WITH_VARIANT: AssetDetail = {
  ...SHOT_1,
  loupe_url: '/media/proxy/101/loupe_2560',
  original_url: '/media/original/101',
  live_video_url: null,
  byte_size: 4_200_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  variants: [SYNTH_VARIANT],
};

function setupAppMocks() {
  vi.spyOn(apiClient, 'getBootstrap').mockResolvedValue({
    theme: {
      theme_name: 'tokyo-night',
      source: 'default',
      tokens: {},
    },
    libraries: [
      {
        id: 1,
        name: 'Main Library',
        root_path: '/photos',
        role: 'main',
        is_inbox: false,
        enabled: true,
        allow_in_place_xmp: false,
        asset_count: 2,
      },
    ],
    offline_mode: false,
    version: '0.1.0',
  } as never);

  vi.spyOn(apiClient, 'getPipelineStatus').mockResolvedValue({
    lanes: [],
    counts: { queued: 0, running: 0, succeeded: 0, failed: 0, paused: 0 },
    llama_status: {
      reachable: false,
      base_url: 'http://127.0.0.1:1234',
      loaded_models: [],
      active_model: null,
    },
    offline_mode: false,
  } as never);

  vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] } as never);
  vi.spyOn(apiClient, 'getPeople').mockResolvedValue({ people: [] } as never);
  vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
    settings: {
      offline_mode: 'false',
      cloud_provider: 'gemini',
      likeness_refs_default: 'false',
    },
    secrets: {
      gemini_api_key: { configured: true },
      openai_compat_api_key: { configured: false },
    },
  } as never);
  vi.spyOn(apiClient, 'getTimelineBuckets').mockResolvedValue({ buckets: [] } as never);
  vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
    items: [SHOT_1, SHOT_2],
    next_cursor: null,
    total_count: 2,
  });
  vi.spyOn(apiClient, 'getAssetFaces').mockResolvedValue({ faces: [] } as never);
  vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
    asset_id: 101,
    active_stack: null,
    stack_history: [],
    proposals: [],
    variants: [SYNTH_VARIANT],
    shadow_xmp_exists: false,
    active_cloud_jobs: [],
  });

  vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue({
    operation_type: 'cloud_synthesize_best',
    provider: 'gemini',
    provider_label: 'Google Gemini',
    model_id: 'gemini-nano-banana-3',
    asset_count: 2,
    asset_ids: [101, 102],
    untagged_total: 0,
    proxy_tier: 'loupe_2560',
    max_proxy_long_edge: 2560,
    estimated_payload_mb: 1.8,
    estimated_input_tokens: 4200,
    estimated_output_tokens: 1024,
    estimated_cost_usd: 0.06,
    monthly_spent_usd: 0.25,
    monthly_budget_usd: 25.0,
    remaining_budget_usd: 24.75,
    would_exceed_budget: false,
    offline_mode: false,
    api_key_configured: true,
    exif_stripped: true,
    pricing_note: 'Nano Banana 3 4K image output',
    likeness_references: [],
  });
}

describe('App Nano Banana 3 auto-watch & auto-open Before/After Split', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('approving async cloud_synthesize_best shows floating Generating pill, polls until succeeded, auto-opens Loupe in split mode with new variant, and shows ready toast', async () => {
    setupAppMocks();
    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 321,
      job_id: 654,
      provider: 'gemini',
      enqueued_count: 1,
      status: 'approved',
      expires_at: '2026-12-24T02:00:00Z',
      estimated_cost_usd: 0.06,
      model_id: 'gemini-nano-banana-3',
      proxy_tier: 'loupe_2560',
      max_proxy_long_edge: 2560,
    });
    const pollSpy = vi
      .spyOn(apiClient, 'getCloudApprovalResult')
      .mockResolvedValueOnce({
        approval_id: 321,
        operation_type: 'cloud_synthesize_best',
        status: 'running',
        error: null,
        result: null,
      })
      .mockResolvedValueOnce({
        approval_id: 321,
        operation_type: 'cloud_synthesize_best',
        status: 'succeeded',
        error: null,
        result: {
          variant_id: 888,
          variant_url: '/media/variant/888',
          asset_id: 101,
          variant_type: 'best_take_synthesis',
          width: 3840,
          height: 2160,
          model_id: 'gemini-nano-banana-3',
          provider: 'gemini',
        },
      });
    const getAssetSpy = vi
      .spyOn(apiClient, 'getAsset')
      .mockResolvedValue(ASSET_DETAIL_WITH_VARIANT);

    render(<App />);

    // Wait for Timeline tiles to render (multi-select both photos, then open CompareSelectedModal)
    fireEvent.click(await screen.findByTestId('tile-select-101'));
    fireEvent.click(screen.getByTestId('tile-select-102'));

    // Open CompareSelectedModal from Timeline bulk action bar
    fireEvent.click(await screen.findByTestId('timeline-compare-btn'));

    const compareModal = await screen.findByTestId('compare-selected-modal');
    fireEvent.click(within(compareModal).getByTestId('compare-synthesize-best-btn'));

    // CloudApprovalModal opens for cloud_synthesize_best
    const approvalModal = await screen.findByTestId('cloud-approval-modal');
    await within(approvalModal).findByTestId('cloud-estimated-cost');

    // Switch to fake timers right before approving so we control the 2s polling cleanly
    vi.useFakeTimers();

    await act(async () => {
      fireEvent.click(
        within(approvalModal).getByRole('button', { name: /Approve & Send to Cloud/i }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(approveSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        operation_type: 'cloud_synthesize_best',
        sync_execute: false,
      }),
    );

    // Floating non-blocking progress pill appears in bottom-right corner
    const pill = screen.getByTestId('nano-pending-pill');
    expect(pill).toHaveTextContent('Nano Banana 3 is generating Best Take (4K)…');

    // First poll at 2s -> still running, pill remains visible
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(pollSpy).toHaveBeenCalledTimes(1);
    expect(pollSpy).toHaveBeenCalledWith(321);
    expect(screen.getByTestId('nano-pending-pill')).toBeInTheDocument();

    // Second poll at 4s -> succeeded -> pill disappears, ready toast appears, Loupe auto-opens in split mode!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(pollSpy).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('nano-pending-pill')).not.toBeInTheDocument();

    const readyToast = screen.getByTestId('nano-ready-toast');
    expect(readyToast).toHaveTextContent('Best Take Ready (3840×2160)');
    expect(within(readyToast).getByTestId('nano-ready-view-btn')).toHaveTextContent(
      'View Before / After',
    );

    // Loupe opened on asset 101 directly into Before / After Split Slider with the new variant
    expect(getAssetSpy).toHaveBeenCalledWith(101);
    const slider = screen.getByTestId('before-after-slider');
    expect(slider).toBeInTheDocument();
    expect(slider).toHaveTextContent('Synthesized Best Photo');
  });

  it('shows clear error toast when polled Nano Banana job fails', async () => {
    setupAppMocks();
    vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 444,
      job_id: 777,
      provider: 'gemini',
      enqueued_count: 1,
      status: 'approved',
      expires_at: '2026-12-24T02:00:00Z',
      estimated_cost_usd: 0.06,
      model_id: 'gemini-nano-banana-3',
      proxy_tier: 'loupe_2560',
      max_proxy_long_edge: 2560,
    });
    vi.spyOn(apiClient, 'getCloudApprovalResult').mockResolvedValueOnce({
      approval_id: 444,
      operation_type: 'cloud_synthesize_best',
      status: 'failed',
      error: 'Gemini returned 503 overloaded',
      result: null,
    });

    render(<App />);

    fireEvent.click(await screen.findByTestId('tile-select-101'));
    fireEvent.click(screen.getByTestId('tile-select-102'));
    fireEvent.click(await screen.findByTestId('timeline-compare-btn'));

    const compareModal = await screen.findByTestId('compare-selected-modal');
    fireEvent.click(within(compareModal).getByTestId('compare-synthesize-best-btn'));

    const approvalModal = await screen.findByTestId('cloud-approval-modal');
    await within(approvalModal).findByTestId('cloud-estimated-cost');

    vi.useFakeTimers();
    await act(async () => {
      fireEvent.click(
        within(approvalModal).getByRole('button', { name: /Approve & Send to Cloud/i }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByTestId('nano-pending-pill')).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
      await Promise.resolve();
    });

    expect(screen.queryByTestId('nano-pending-pill')).not.toBeInTheDocument();
    const errToast = screen.getByTestId('nano-error-toast');
    expect(errToast).toHaveTextContent('Best Take failed');
    expect(errToast).toHaveTextContent('Gemini returned 503 overloaded');
  });
});
