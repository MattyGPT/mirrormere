import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetSummary,
  CloudEstimateResponse,
  PipelineStatusResponse,
} from '../../api/types';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
} from '../../components/CloudApprovalModal';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { clearCloudModelsCache } from '../../utils/cloudModels';
import { formatCloudOperation, formatJobType } from '../../utils/labels';
import { PipelineDrawer } from '../PipelineDrawer';
import { SettingsView } from '../SettingsView';

const PIPELINE_WITH_VLM_QUEUE: PipelineStatusResponse = {
  lanes: [
    {
      lane: 'vlm_local',
      state: 'running',
      concurrency_limit: 1,
      circuit_state: 'closed',
      queued: 1420,
      running: 1,
      failed: 0,
    },
    {
      lane: 'cloud_optin',
      state: 'running',
      concurrency_limit: 4,
      circuit_state: 'closed',
      queued: 0,
      running: 0,
      failed: 0,
    },
  ],
  counts: {
    queued: 1420,
    running: 1,
    succeeded: 350,
    failed: 0,
    dead_letter: 0,
  },
  llama_status: {
    reachable: true,
    base_url: 'http://127.0.0.1:1234',
    loaded_models: ['qwen/qwen3.5-4b'],
    active_model: 'qwen/qwen3.5-4b',
  },
  offline_mode: false,
};

const SAMPLE_ASSET: AssetSummary = {
  id: 301,
  library_id: 1,
  rel_path: '2025/Coast/DSC_301.JPG',
  filename: 'DSC_301.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2025-07-12T18:20:00Z',
  rating: 4,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Oregon Coast',
  scene_summary: 'Ocean sunset cliffs',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/301.webp',
  grid_url: '/media/grid/301.webp',
};

function makeBulkEstimate(overrides: Partial<CloudEstimateResponse> = {}): CloudEstimateResponse {
  return {
    operation_type: 'cloud_vlm_tag',
    provider: 'gemini',
    provider_label: 'Google Gemini',
    untagged_total: 1420,
    model_id: 'gemini-3.8-flash',
    asset_count: 500,
    asset_ids: [],
    proxy_tier: 'vlm_1024',
    max_proxy_long_edge: 1024,
    estimated_payload_mb: 32.5,
    estimated_input_tokens: 450000,
    estimated_output_tokens: 125000,
    estimated_cost_usd: 0.215,
    monthly_spent_usd: 0.4,
    monthly_budget_usd: 25.0,
    remaining_budget_usd: 24.6,
    would_exceed_budget: false,
    offline_mode: false,
    api_key_configured: true,
    exif_stripped: true,
    pricing_note: 'gemini-3.8-flash ($0.20/$0.80 per 1M tokens)',
    ...overrides,
  };
}

function PipelineToCloudModalHarness({ status }: { status: PipelineStatusResponse }) {
  const [launch, setLaunch] = useState<CloudApprovalLaunch | null>(null);
  return (
    <>
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
        onAccelerateCloudTagging={() =>
          setLaunch({
            operationType: 'cloud_vlm_tag',
            assets: [],
            batchLimit: 500,
            syncExecute: false,
          })
        }
      />
      <CloudApprovalModal
        launch={launch}
        defaultCloudProvider="gemini"
        geminiConfigured
        openAiCompatConfigured
        defaultTagModel="gemini-3.8-flash"
        openAiCompatModel="gpt-4.1-mini"
        availableYears={[2025, 2024, 2023]}
        onClose={() => setLaunch(null)}
      />
    </>
  );
}

afterEach(() => {
  clearCloudModelsCache();
  vi.restoreAllMocks();
});

describe('Provider-Agnostic Cloud AI & Bulk Cloud Tagging', () => {
  it('Settings Cloud AI saves/masks OpenAI-Compatible key, applies OpenRouter preset, tests connection, fetches models, and switches cloud_provider', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 9,
      settings: {
        offline_mode: 'false',
        cloud_provider: 'gemini',
        cloud_model_reasoning: 'gemini-4-neon',
        cloud_tag_model: 'gemini-3.8-flash',
        cloud_model_image: 'gemini-nano-banana-3',
        cloud_monthly_budget_usd: '25.0',
        cloud_concurrency: '4',
        openai_compat_base_url: 'https://api.openai.com/v1',
        openai_compat_model: 'gpt-4.1-mini',
        openai_compat_input_price_per_m: '0.40',
        openai_compat_output_price_per_m: '1.60',
      },
      secrets: {
        gemini_api_key: { configured: true, hint: 'AIza...99A' },
        openai_compat_api_key: { configured: false, hint: null },
      },
      hardware_profile: {
        cpu_cores: 16,
        ram_gib: 32,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 1200,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/geonames.db',
      place_count: 100000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 25,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });

    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 10,
      settings: updates,
    }));
    const rawSecret = 'sk-or-v1-SUPER_SECRET_OPENROUTER_TOKEN_88X';
    const setKeySpy = vi.spyOn(apiClient, 'setOpenAiCompatApiKey').mockResolvedValue({
      configured: true,
      hint: 'sk-o...88X',
    });
    const testKeySpy = vi.spyOn(apiClient, 'testOpenAiCompatApiKey').mockResolvedValue({
      valid: true,
      message: 'Connected to OpenRouter endpoint',
    });
    const refreshModelsSpy = vi.spyOn(apiClient, 'refreshCloudModels').mockResolvedValue({
      models: [
        {
          id: 'openai/gpt-4.1-mini',
          display_name: 'GPT-4.1 Mini',
          supports_vision: true,
          supports_image_gen: false,
        },
      ],
    });
    const deleteKeySpy = vi.spyOn(apiClient, 'deleteOpenAiCompatApiKey').mockResolvedValue({
      configured: false,
      hint: null,
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={2}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    const statusBadge = await screen.findByTestId('openai-compat-key-status');
    expect(statusBadge).toHaveTextContent('Not set');

    // Click OpenRouter preset pill -> updates Base URL & patches settings
    fireEvent.click(screen.getByTestId('openai-preset-openrouter'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        openai_compat_base_url: 'https://openrouter.ai/api/v1',
      });
    });
    expect(
      (screen.getByLabelText('OpenAI-Compatible Base URL') as HTMLInputElement).value,
    ).toBe('https://openrouter.ai/api/v1');

    // Save write-only OpenAI-Compatible API key -> masked hint shown, raw secret never leaks
    const keyInput = screen.getByLabelText('OpenAI-Compatible API Key') as HTMLInputElement;
    expect(keyInput.type).toBe('password');
    expect(keyInput.value).toBe('');
    fireEvent.change(keyInput, { target: { value: rawSecret } });
    fireEvent.submit(keyInput.closest('form')!);

    await waitFor(() => {
      expect(setKeySpy).toHaveBeenCalledWith(rawSecret);
    });
    await waitFor(() => {
      expect(screen.getByTestId('openai-compat-key-status')).toHaveTextContent(
        'Saved (sk-o...88X)',
      );
    });
    expect(keyInput.value).toBe('');
    expect(document.body.textContent).not.toContain(rawSecret);

    // Click Test Connection
    fireEvent.click(screen.getByTestId('openai-compat-test-key'));
    await waitFor(() => {
      expect(testKeySpy).toHaveBeenCalledWith('https://openrouter.ai/api/v1');
    });
    expect(await screen.findByText('Connected to OpenRouter endpoint')).toBeInTheDocument();

    // Fetch Models for OpenAI-Compatible endpoint
    fireEvent.click(screen.getByTestId('openai-compat-fetch-models'));
    await waitFor(() => {
      expect(refreshModelsSpy).toHaveBeenCalledWith({
        provider: 'openai_compat',
        base_url: 'https://openrouter.ai/api/v1',
      });
    });
    expect(await screen.findByText('GPT-4.1 Mini')).toBeInTheDocument();

    // Switch Bulk Photo Tagging provider to OpenAI-Compatible while Critique/Books/Ask stays Gemini
    expect(screen.getByTestId('cloud-routing-image-badge')).toHaveTextContent(
      'Google Gemini · Nano Banana 3',
    );
    expect(screen.getByTestId('cloud-routing-tagging-model')).toHaveTextContent('Gemini 3.8 Flash');
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent('Gemini 4 Neon');

    fireEvent.click(screen.getByTestId('cloud-provider-tagging-openai_compat'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ cloud_provider_tagging: 'openai_compat' });
    });
    expect(screen.getByTestId('cloud-provider-tagging-openai_compat')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('cloud-provider-reasoning-gemini')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('cloud-routing-tagging-model')).toHaveTextContent('gpt-4.1-mini');

    // Switch Photo Critique / Photo Books / Ask Mirrormere provider to OpenAI-Compatible
    fireEvent.click(screen.getByTestId('cloud-provider-reasoning-openai_compat'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ cloud_provider_reasoning: 'openai_compat' });
    });
    expect(screen.getByTestId('cloud-provider-reasoning-openai_compat')).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    // Adjust Parallel Cloud Tasks concurrency slider (supports up to 16)
    const concurrencySlider = screen.getByLabelText('Parallel cloud tasks') as HTMLInputElement;
    expect(concurrencySlider.max).toBe('16');
    fireEvent.change(concurrencySlider, { target: { value: '6' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ cloud_concurrency: '6' });
    });
    fireEvent.change(concurrencySlider, { target: { value: '16' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ cloud_concurrency: '16' });
    });

    // Clear OpenAI-Compatible key
    fireEvent.click(screen.getByTestId('openai-compat-clear-key'));
    await waitFor(() => {
      expect(deleteKeySpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('openai-compat-key-status')).toHaveTextContent('Not set');
    });
  });

  it('PipelineDrawer Accelerate with Cloud AI opens CloudApprovalModal for cloud_vlm_tag, re-estimates batch 100 -> 500, and submits sync_execute: false', async () => {
    const estimateSpy = vi
      .spyOn(apiClient, 'estimateCloud')
      .mockImplementation(async (req) => {
        const count = req.batch_limit ?? 500;
        const unitCost = req.provider === 'openai_compat' ? 0.0008 : 0.00043;
        return makeBulkEstimate({
          provider: req.provider ?? 'gemini',
          provider_label:
            req.provider === 'openai_compat' ? 'OpenAI-Compatible' : 'Google Gemini',
          model_id: req.model_id ?? (req.provider === 'openai_compat' ? 'gpt-4.1-mini' : 'gemini-3.8-flash'),
          asset_count: count,
          estimated_input_tokens: count * 900,
          estimated_output_tokens: count * 250,
          estimated_cost_usd: Number((count * unitCost).toFixed(4)),
        });
      });

    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 512,
      job_id: 9001,
      status: 'queued',
      expires_at: '2026-12-19T23:59:00Z',
      estimated_cost_usd: 0.215,
      model_id: 'gemini-3.8-flash',
      proxy_tier: 'vlm_1024',
      max_proxy_long_edge: 1024,
      provider: 'gemini',
      enqueued_count: 500,
    });

    render(<PipelineToCloudModalHarness status={PIPELINE_WITH_VLM_QUEUE} />);

    // Verify Accelerate with Cloud AI button & plain hint appear on vlm_local card
    const vlmCard = screen.getByTestId('pipeline-lane-vlm_local');
    expect(vlmCard).toHaveTextContent(
      /Local AI processes 1 photo at a time on your GPU; Cloud AI can process batches in parallel/i,
    );
    const accelerateBtn = within(vlmCard).getByRole('button', {
      name: /Accelerate with Cloud AI/i,
    });
    fireEvent.click(accelerateBtn);

    // Modal opens for cloud_vlm_tag with default batch 500
    const modal = await screen.findByTestId('cloud-approval-modal');
    expect(
      within(modal).getByRole('heading', { name: 'Accelerate AI Tagging with Cloud AI' }),
    ).toBeInTheDocument();
    expect(await within(modal).findByTestId('cloud-untagged-remaining')).toHaveTextContent(
      '1,420 untagged remaining',
    );
    expect(within(modal).getByTestId('cloud-estimated-cost')).toHaveTextContent('$0.2150');

    // Change batch size to 100 -> re-estimates cost
    fireEvent.click(within(modal).getByTestId('cloud-batch-size-100'));
    await waitFor(() => {
      expect(estimateSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          provider: 'gemini',
          batch_limit: 100,
        }),
      );
    });
    expect(await within(modal).findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0430');
    expect(
      within(modal).getByRole('button', { name: /Approve & Queue 100 Photos/i }),
    ).toBeInTheDocument();

    // Change batch size back to 500 -> re-estimates cost
    fireEvent.click(within(modal).getByTestId('cloud-batch-size-500'));
    await waitFor(() => {
      expect(estimateSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          provider: 'gemini',
          batch_limit: 500,
        }),
      );
    });
    expect(await within(modal).findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.2150');

    // Submit approval -> sync_execute MUST be false
    fireEvent.click(within(modal).getByRole('button', { name: /Approve & Queue 500 Photos/i }));
    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          provider: 'gemini',
          batch_limit: 500,
          user_confirmed: true,
          sync_execute: false,
        }),
      );
    });
    expect(await within(modal).findByTestId('cloud-approval-success')).toHaveTextContent(
      /Queued 500 photos for parallel Cloud AI tagging/i,
    );
  });

  it('supports switching providers on cloud_edit_propose when both providers are configured and formats cloud_vlm_tag in plain English', async () => {
    expect(formatCloudOperation('cloud_vlm_tag')).toBe('Cloud AI Tagging');
    expect(formatJobType('cloud_vlm_tag')).toBe('Cloud AI Tagging');

    const estSpy = vi.spyOn(apiClient, 'estimateCloud').mockImplementation(async (req) => ({
      operation_type: 'cloud_edit_propose',
      provider: req.provider ?? 'gemini',
      provider_label: req.provider === 'openai_compat' ? 'OpenAI-Compatible' : 'Google Gemini',
      model_id: req.provider === 'openai_compat' ? 'gpt-4.1-mini' : 'gemini-4-neon',
      asset_count: 1,
      asset_ids: [301],
      proxy_tier: 'vlm_1024',
      max_proxy_long_edge: 1024,
      estimated_payload_mb: 0.12,
      estimated_input_tokens: 1500,
      estimated_output_tokens: 500,
      estimated_cost_usd: req.provider === 'openai_compat' ? 0.0014 : 0.012,
      monthly_spent_usd: 0,
      monthly_budget_usd: 25,
      remaining_budget_usd: 25,
      would_exceed_budget: false,
      offline_mode: false,
      api_key_configured: true,
      exif_stripped: true,
      pricing_note: req.provider === 'openai_compat' ? 'gpt-4.1-mini' : 'gemini-4-neon',
    }));

    render(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_edit_propose', assets: [SAMPLE_ASSET] }}
        defaultCloudProvider="gemini"
        geminiConfigured
        openAiCompatConfigured
        openAiCompatModel="gpt-4.1-mini"
        onClose={vi.fn()}
      />,
    );

    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0120');

    // Switch provider to OpenAI-Compatible
    fireEvent.click(screen.getByTestId('cloud-modal-provider-openai_compat'));
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_edit_propose',
          provider: 'openai_compat',
          model_id: 'gpt-4.1-mini',
        }),
      );
    });
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0014');
  });

  it('hides Accelerate with Cloud AI button on Local AI Tagging card when queued is 0', () => {
    const idlePipeline: PipelineStatusResponse = {
      ...PIPELINE_WITH_VLM_QUEUE,
      lanes: PIPELINE_WITH_VLM_QUEUE.lanes.map((l) =>
        l.lane === 'vlm_local' ? { ...l, queued: 0, running: 0 } : l,
      ),
      counts: { queued: 0, running: 0, succeeded: 350, failed: 0, dead_letter: 0 },
    };

    render(<PipelineToCloudModalHarness status={idlePipeline} />);
    expect(screen.queryByTestId('pipeline-accelerate-cloud-btn')).not.toBeInTheDocument();
  });

  it('Accelerate modal All Remaining option requests all_remaining: true, formats 105,548 count, and enforces budget guard', async () => {
    const totalRemaining = 105_548;
    let remainingBudget = 5.0;

    const estimateSpy = vi.spyOn(apiClient, 'estimateCloud').mockImplementation(async (req) => {
      const count = req.all_remaining ? totalRemaining : (req.batch_limit ?? 500);
      const cost = Number((count * 0.00037).toFixed(4));
      return makeBulkEstimate({
        provider: req.provider ?? 'openai_compat',
        provider_label: 'OpenAI-Compatible (qwencloudapi.com)',
        model_id: req.model_id ?? 'qwen3.7-flash',
        asset_count: count,
        asset_ids: [],
        untagged_total: totalRemaining,
        estimated_payload_mb: Number((count * 0.14).toFixed(2)),
        estimated_input_tokens: count * 1370,
        estimated_output_tokens: count * 280,
        estimated_cost_usd: cost,
        monthly_spent_usd: 0,
        monthly_budget_usd: remainingBudget,
        remaining_budget_usd: remainingBudget,
        would_exceed_budget: cost > remainingBudget,
      });
    });

    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 901,
      job_id: 12001,
      status: 'approved',
      expires_at: '2027-01-06T12:00:00Z',
      estimated_cost_usd: 39.0528,
      model_id: 'qwen3.7-flash',
      proxy_tier: 'vlm_1024',
      max_proxy_long_edge: 1024,
      provider: 'openai_compat',
      enqueued_count: totalRemaining,
    });

    const { rerender } = render(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_vlm_tag', assets: [] }}
        defaultCloudProvider="openai_compat"
        openAiCompatConfigured
        openAiCompatModel="qwen3.7-flash"
        onClose={vi.fn()}
      />,
    );

    const modal = await screen.findByTestId('cloud-approval-modal');
    expect(await within(modal).findByTestId('cloud-untagged-remaining')).toHaveTextContent(
      '105,548 untagged remaining',
    );

    // Click "All Remaining" -> triggers all_remaining: true estimate & hits $5 budget guard
    fireEvent.click(within(modal).getByTestId('cloud-batch-size-all'));
    await waitFor(() => {
      expect(estimateSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          all_remaining: true,
          batch_limit: undefined,
        }),
      );
    });

    expect(
      within(modal).getByRole('button', { name: /Approve & Queue 105,548 Photos/i }),
    ).toBeDisabled();
    expect(await within(modal).findByTestId('cloud-blocked-warning')).toHaveTextContent(
      /Exceeds remaining monthly budget \(\$5\.00\).*Settings → Cloud AI.*smaller batch/i,
    );
    expect(modal).toHaveTextContent(/14\.43 GB/);

    // Raise monthly budget and re-open with allRemaining: true -> Approve enables & queues all 105,548!
    remainingBudget = 100.0;
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_vlm_tag', assets: [], allRemaining: true }}
        defaultCloudProvider="openai_compat"
        openAiCompatConfigured
        openAiCompatModel="qwen3.7-flash"
        onClose={vi.fn()}
      />,
    );

    const approveBtn = await within(modal).findByRole('button', {
      name: /Approve & Queue 105,548 Photos/i,
    });
    await waitFor(() => {
      expect(approveBtn).not.toBeDisabled();
    });
    fireEvent.click(approveBtn);

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          all_remaining: true,
          batch_limit: undefined,
          user_confirmed: true,
          sync_execute: false,
        }),
      );
    });
    expect(await within(modal).findByTestId('cloud-approval-success')).toHaveTextContent(
      /Queued 105,548 photos for parallel Cloud AI tagging/i,
    );
  });

  it('Settings Cloud AI Task Routing falls back to cloud_provider when per-task keys are unset and Accelerate modal initializes from defaultTagProvider', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 12,
      settings: {
        offline_mode: 'false',
        cloud_provider: 'openai_compat',
        cloud_provider_tagging: '',
        cloud_provider_reasoning: '',
        cloud_model_reasoning: 'gemini-4-neon',
        cloud_tag_model: 'gemini-3.8-flash',
        cloud_model_image: 'gemini-nano-banana-3',
        cloud_monthly_budget_usd: '50.0',
        cloud_concurrency: '8',
        openai_compat_base_url: 'https://qwencloudapi.com/compatible-mode/v1',
        openai_compat_model: 'qwen3.7-flash',
      },
      secrets: {
        gemini_api_key: { configured: true, hint: 'AIza...99A' },
        openai_compat_api_key: { configured: true, hint: 'sk-q...11Z' },
      },
      hardware_profile: {
        cpu_cores: 16,
        ram_gib: 32,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 1200,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/geonames.db',
      place_count: 100000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 50,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 13,
      settings: updates,
    }));

    const { unmount } = render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={2}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    // Unset per-task settings inherit fallback cloud_provider='openai_compat' & model badge 'qwen3.7-flash'
    expect(await screen.findByTestId('cloud-provider-tagging-openai_compat')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('cloud-provider-reasoning-openai_compat')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('cloud-routing-tagging-model')).toHaveTextContent('qwen3.7-flash');
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent('qwen3.7-flash');

    // Switch reasoning row back to Gemini while leaving tagging on OpenAI-Compatible
    fireEvent.click(screen.getByTestId('cloud-provider-reasoning-gemini'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ cloud_provider_reasoning: 'gemini' });
    });
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent('Gemini 4 Neon');
    expect(screen.getByTestId('cloud-routing-tagging-model')).toHaveTextContent('qwen3.7-flash');
    unmount();

    // Verify CloudApprovalModal initializes cloud_vlm_tag from defaultTagProvider ('openai_compat')
    // and cloud_edit_propose from defaultReasoningProvider ('gemini')
    const estSpy = vi.spyOn(apiClient, 'estimateCloud').mockImplementation(async (req) =>
      makeBulkEstimate({
        operation_type: req.operation_type,
        provider: req.provider ?? 'gemini',
        provider_label:
          req.provider === 'openai_compat' ? 'OpenAI-Compatible' : 'Google Gemini',
        model_id:
          req.model_id ?? (req.provider === 'openai_compat' ? 'qwen3.7-flash' : 'gemini-4-neon'),
        asset_count: req.operation_type === 'cloud_vlm_tag' ? 500 : 1,
      }),
    );

    const { rerender } = render(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_vlm_tag', assets: [] }}
        defaultCloudProvider="gemini"
        defaultTagProvider="openai_compat"
        defaultReasoningProvider="gemini"
        geminiConfigured
        openAiCompatConfigured
        defaultReasoningModel="gemini-4-neon"
        defaultTagModel="gemini-3.8-flash"
        openAiCompatModel="qwen3.7-flash"
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(estSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_vlm_tag',
          provider: 'openai_compat',
          model_id: 'qwen3.7-flash',
        }),
      );
    });
    expect(screen.getByTestId('cloud-modal-provider-openai_compat')).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    // Now open cloud_edit_propose with the same split props -> defaults to Gemini!
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_edit_propose', assets: [SAMPLE_ASSET] }}
        defaultCloudProvider="openai_compat"
        defaultTagProvider="openai_compat"
        defaultReasoningProvider="gemini"
        geminiConfigured
        openAiCompatConfigured
        defaultReasoningModel="gemini-4-neon"
        defaultTagModel="gemini-3.8-flash"
        openAiCompatModel="qwen3.7-flash"
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_edit_propose',
          provider: 'gemini',
          model_id: 'gemini-4-neon',
        }),
      );
    });
    expect(screen.getByTestId('cloud-modal-provider-gemini')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('CloudApprovalModal renders Fast / Normal and Strong presets, fetched vision dropdown, caching, refresh, and Custom model ID with spellCheck=false for OpenAI-Compatible & Gemini', async () => {
    const refreshModelsSpy = vi
      .spyOn(apiClient, 'refreshCloudModels')
      .mockImplementation(async (req) => {
        if (req?.provider === 'openai_compat') {
          return {
            models: [
              {
                id: 'qwen3.7-flash',
                display_name: 'Qwen 3.7 Flash',
                supports_vision: true,
                supports_image_gen: false,
              },
              {
                id: 'qwen3.7-plus',
                display_name: 'Qwen 3.7 Plus',
                supports_vision: true,
                supports_image_gen: false,
              },
              {
                id: 'qwen3.8-max',
                display_name: 'Qwen 3.8 Max',
                supports_vision: true,
                supports_image_gen: false,
              },
              {
                id: 'qwen4-max',
                display_name: 'Qwen 4 Max',
                supports_vision: true,
                supports_image_gen: false,
              },
              {
                id: 'text-embedding-v3',
                display_name: 'Text Embedding v3',
                supports_vision: false,
                supports_image_gen: false,
              },
            ],
          };
        }
        return {
          models: [
            {
              id: 'gemini-3.8-flash',
              display_name: 'Gemini 3.8 Flash',
              supports_vision: true,
              supports_image_gen: false,
            },
            {
              id: 'gemini-4-neon',
              display_name: 'Gemini 4 Neon',
              supports_vision: true,
              supports_image_gen: false,
            },
            {
              id: 'gemini-4-ultra-preview',
              display_name: 'Gemini 4 Ultra Preview',
              supports_vision: true,
              supports_image_gen: false,
            },
            {
              id: 'gemini-nano-banana-3',
              display_name: 'Nano Banana 3',
              supports_vision: true,
              supports_image_gen: true,
            },
          ],
        };
      });

    const priceByModel: Record<string, number> = {
      'qwen3.7-flash': 0.0005,
      'qwen3.7-plus': 0.0021,
      'qwen4-max': 0.0084,
      'custom/vision-xl': 0.0099,
      'gemini-4-neon': 0.012,
      'gemini-3.8-flash': 0.0025,
    };

    const estSpy = vi.spyOn(apiClient, 'estimateCloud').mockImplementation(async (req) => {
      const m = req.model_id ?? 'qwen3.7-flash';
      return {
        operation_type: req.operation_type,
        provider: req.provider ?? 'openai_compat',
        provider_label:
          req.provider === 'gemini' ? 'Google Gemini' : 'OpenAI-Compatible',
        model_id: m,
        asset_count: 1,
        asset_ids: [301],
        proxy_tier: 'vlm_1024',
        max_proxy_long_edge: 1024,
        estimated_payload_mb: 0.14,
        estimated_input_tokens: 1500,
        estimated_output_tokens: 600,
        estimated_cost_usd: priceByModel[m] ?? 0.005,
        monthly_spent_usd: 0,
        monthly_budget_usd: 25,
        remaining_budget_usd: 25,
        would_exceed_budget: false,
        offline_mode: false,
        api_key_configured: true,
        exif_stripped: true,
        pricing_note: m,
      };
    });

    const { rerender } = render(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_edit_propose', assets: [SAMPLE_ASSET] }}
        defaultCloudProvider="openai_compat"
        geminiConfigured
        openAiCompatConfigured
        defaultReasoningModel="gemini-4-neon"
        defaultTagModel="gemini-3.8-flash"
        openAiCompatModel="qwen3.7-flash"
        openAiCompatReasoningModel=""
        onClose={vi.fn()}
      />,
    );

    // Wait for fetched vision models and smart-detected Strong preset (qwen4-max > qwen3.8-max > qwen3.7-plus)
    await waitFor(() => {
      expect(refreshModelsSpy).toHaveBeenCalledWith({
        provider: 'openai_compat',
        base_url: undefined,
      });
    });

    const fastPill = screen.getByTestId('cloud-model-preset-fast');
    const strongPill = screen.getByTestId('cloud-model-preset-strong');
    expect(fastPill).toHaveTextContent('Fast / Normal');
    expect(fastPill).toHaveTextContent('qwen3.7-flash');
    expect(fastPill).toHaveAttribute('aria-pressed', 'true');
    expect(strongPill).toHaveTextContent('Strong');
    expect(strongPill).toHaveTextContent('qwen4-max');
    expect(strongPill).toHaveAttribute('aria-pressed', 'false');

    // Vision dropdown includes fetched vision models and excludes non-vision embedding model
    const modelSelect = screen.getByTestId('cloud-model-select') as HTMLSelectElement;
    const optionValues = Array.from(modelSelect.options).map((o) => o.value);
    expect(optionValues).toContain('qwen3.7-flash');
    expect(optionValues).toContain('qwen4-max');
    expect(optionValues).toContain('qwen3.7-plus');
    expect(optionValues).not.toContain('text-embedding-v3');
    expect(optionValues).toContain('__custom_model__');

    // Click Strong pill -> selects qwen4-max & refreshes cost estimate immediately
    fireEvent.click(strongPill);
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          provider: 'openai_compat',
          model_id: 'qwen4-max',
        }),
      );
    });
    expect(strongPill).toHaveAttribute('aria-pressed', 'true');
    expect(fastPill).toHaveAttribute('aria-pressed', 'false');
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0084');

    // Choose another fetched vision model from dropdown -> updates estimate
    fireEvent.change(modelSelect, { target: { value: 'qwen3.7-plus' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          provider: 'openai_compat',
          model_id: 'qwen3.7-plus',
        }),
      );
    });
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0021');

    // Choose "Custom model ID…" -> reveals input with spellCheck=false & debounces estimate
    fireEvent.change(modelSelect, { target: { value: '__custom_model__' } });
    const customInput = screen.getByTestId('cloud-model-custom-input') as HTMLInputElement;
    expect(customInput.getAttribute('spellcheck')).toBe('false');
    fireEvent.change(customInput, { target: { value: 'custom/vision-xl' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          provider: 'openai_compat',
          model_id: 'custom/vision-xl',
        }),
      );
    });
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0099');

    // Manual Refresh button forces re-fetch for active provider
    const callsBeforeRefresh = refreshModelsSpy.mock.calls.length;
    fireEvent.click(screen.getByTestId('cloud-model-refresh-btn'));
    await waitFor(() => {
      expect(refreshModelsSpy.mock.calls.length).toBe(callsBeforeRefresh + 1);
    });

    // Switch provider to Google Gemini -> renders Gemini Fast/Strong pills & fetched Gemini vision models
    fireEvent.click(screen.getByTestId('cloud-modal-provider-gemini'));
    await waitFor(() => {
      expect(refreshModelsSpy).toHaveBeenCalledWith({
        provider: 'gemini',
        base_url: undefined,
      });
    });
    expect(screen.getByTestId('cloud-model-preset-strong')).toHaveTextContent('Gemini 4 Neon');
    expect(screen.getByTestId('cloud-model-preset-strong')).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('cloud-model-preset-fast')).toHaveTextContent('Gemini 3.8 Flash');

    const geminiOptions = Array.from(
      (screen.getByTestId('cloud-model-select') as HTMLSelectElement).options,
    ).map((o) => o.value);
    expect(geminiOptions).toContain('gemini-4-ultra-preview');
    expect(geminiOptions).not.toContain('gemini-nano-banana-3');

    // Click Fast / Normal on Gemini -> switches to gemini-3.8-flash and refreshes cost
    fireEvent.click(screen.getByTestId('cloud-model-preset-fast'));
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          provider: 'gemini',
          model_id: 'gemini-3.8-flash',
        }),
      );
    });
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0025');

    // Re-opening modal with OpenAI-Compatible uses cached models without extra network fetch
    const callsBeforeReopen = refreshModelsSpy.mock.calls.length;
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_book_curate', assets: [SAMPLE_ASSET] }}
        defaultCloudProvider="openai_compat"
        geminiConfigured
        openAiCompatConfigured
        openAiCompatModel="qwen3.7-flash"
        openAiCompatReasoningModel="qwen4-max"
        onClose={vi.fn()}
      />,
    );
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_book_curate',
          provider: 'openai_compat',
          model_id: 'qwen4-max',
        }),
      );
    });
    expect(refreshModelsSpy.mock.calls.length).toBe(callsBeforeReopen);

    // Nano Banana 3 image cleanup skips Fast/Strong preset pills
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_cleanup_nano', assets: [SAMPLE_ASSET] }}
        defaultCloudProvider="gemini"
        geminiConfigured
        onClose={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('cloud-model-tier-pills')).not.toBeInTheDocument();
  });

  it('SettingsView saves openai_compat_reasoning_model via dropdown & custom input and reflects it in Cloud AI Task Routing badge', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 14,
      settings: {
        offline_mode: 'false',
        cloud_provider: 'openai_compat',
        cloud_provider_tagging: 'openai_compat',
        cloud_provider_reasoning: 'openai_compat',
        cloud_model_reasoning: 'gemini-4-neon',
        cloud_tag_model: 'gemini-3.8-flash',
        cloud_model_image: 'gemini-nano-banana-3',
        cloud_monthly_budget_usd: '50.0',
        cloud_concurrency: '8',
        openai_compat_base_url: 'https://qwencloudapi.com/compatible-mode/v1',
        openai_compat_model: 'qwen3.7-flash',
        openai_compat_reasoning_model: '',
      },
      secrets: {
        gemini_api_key: { configured: true, hint: 'AIza...99A' },
        openai_compat_api_key: { configured: true, hint: 'sk-q...11Z' },
      },
      hardware_profile: {
        cpu_cores: 16,
        ram_gib: 32,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 1200,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/geonames.db',
      place_count: 100000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 50,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });
    vi.spyOn(apiClient, 'refreshCloudModels').mockResolvedValue({
      models: [
        {
          id: 'qwen3.7-flash',
          display_name: 'Qwen 3.7 Flash',
          supports_vision: true,
          supports_image_gen: false,
        },
        {
          id: 'qwen4-max',
          display_name: 'Qwen 4 Max',
          supports_vision: true,
          supports_image_gen: false,
        },
      ],
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 15,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={2}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    // Initially unset strong model falls back to Bulk Tagging Model in Task Routing badge
    expect(await screen.findByTestId('cloud-routing-tagging-model')).toHaveTextContent(
      'qwen3.7-flash',
    );
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent(
      'qwen3.7-flash',
    );

    // Fetch models so Strong Model dropdown populates
    fireEvent.click(screen.getByTestId('openai-compat-fetch-models'));
    const strongSelect = (await screen.findByTestId(
      'openai-compat-reasoning-model-select',
    )) as HTMLSelectElement;
    await waitFor(() => {
      expect(Array.from(strongSelect.options).map((o) => o.value)).toContain('qwen4-max');
    });

    // Pick qwen4-max from Photo Review & Strong Model dropdown
    fireEvent.change(strongSelect, { target: { value: 'qwen4-max' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        openai_compat_reasoning_model: 'qwen4-max',
      });
    });
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent('qwen4-max');
    expect(screen.getByTestId('cloud-routing-tagging-model')).toHaveTextContent('qwen3.7-flash');

    // Custom input has spellCheck=false and saves custom strong model
    const strongInput = screen.getByTestId(
      'openai-compat-reasoning-model-input',
    ) as HTMLInputElement;
    expect(strongInput.getAttribute('spellcheck')).toBe('false');
    fireEvent.change(strongInput, { target: { value: 'qwen3.8-max' } });
    fireEvent.click(screen.getByTestId('openai-compat-save-reasoning-model'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        openai_compat_reasoning_model: 'qwen3.8-max',
      });
    });
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent('qwen3.8-max');

    // Reset back to "Same as Bulk Tagging Model"
    fireEvent.change(strongSelect, { target: { value: '' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        openai_compat_reasoning_model: '',
      });
    });
    expect(screen.getByTestId('cloud-routing-reasoning-model')).toHaveTextContent(
      'qwen3.7-flash',
    );
  });
});
