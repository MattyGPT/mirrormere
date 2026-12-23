import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient } from '../../api/client';
import {
  type AssetDetail,
  type AssetSummary,
  type CloudEstimateResponse,
  DEFAULT_PARAMETRIC_RECIPE,
} from '../../api/types';
import { CloudApprovalModal } from '../../components/CloudApprovalModal';
import { useVimRouter } from '../../keyboard/useVimRouter';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { LoupeView } from '../LoupeView';
import { SettingsView } from '../SettingsView';

const SAMPLE_ASSET: AssetSummary = {
  id: 701,
  library_id: 1,
  rel_path: '2024/Alps/DSC_701.JPG',
  filename: 'DSC_701.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2024-08-15T16:30:00Z',
  rating: 4,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: true,
  location_short: 'Bavaria',
  scene_summary: 'Alpine lake with power line on left',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/701.webp',
  grid_url: '/media/grid/701.webp',
};

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_ASSET,
  loupe_url: '/media/loupe/701.webp',
  original_url: '/media/original/701.jpg',
  live_video_url: null,
  byte_size: 6_200_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  variants: [
    {
      id: 41,
      asset_id: 701,
      variant_type: 'generative_cleanup',
      model_id: 'gemini-nano-banana-3',
      prompt_text: 'remove power line',
      is_active: true,
      variant_url: '/media/variant/41',
      created_at: '2026-12-18T15:00:00Z',
    },
  ],
};

function makeEstimate(overrides: Partial<CloudEstimateResponse> = {}): CloudEstimateResponse {
  return {
    operation_type: 'cloud_edit_propose',
    model_id: 'gemini-4-neon',
    asset_count: 1,
    asset_ids: [701],
    proxy_tier: 'vlm_1024',
    max_proxy_long_edge: 1024,
    estimated_payload_mb: 0.14,
    estimated_input_tokens: 1850,
    estimated_output_tokens: 650,
    estimated_cost_usd: 0.0153,
    monthly_spent_usd: 1.25,
    monthly_budget_usd: 25.0,
    remaining_budget_usd: 23.75,
    would_exceed_budget: false,
    offline_mode: false,
    api_key_configured: true,
    exif_stripped: true,
    pricing_note: 'gemini-4-neon ($3/$15 per 1M tokens)',
    ...overrides,
  };
}

function LoupeEditAndCompareHarness() {
  const [editOpen, setEditOpen] = useState(false);
  const [compareMode, setCompareMode] = useState<'original' | 'variant' | 'split'>('original');

  useVimRouter({
    mode: 'loupe',
    pipelineOpen: false,
    onToggleEdit: () => setEditOpen((v) => !v),
    onToggleCompare: () => setCompareMode((m) => (m === 'split' ? 'original' : 'split')),
  });

  return (
    <LoupeView
      summary={SAMPLE_ASSET}
      detail={SAMPLE_DETAIL}
      loadingDetail={false}
      index={0}
      totalCount={1}
      hasPrev={false}
      hasNext={false}
      inspectorOpen={true}
      playToggleSeq={0}
      onClose={vi.fn()}
      onPrev={vi.fn()}
      onNext={vi.fn()}
      onToggleInspector={vi.fn()}
      onRate={vi.fn()}
      onFlag={vi.fn()}
      onSaveCaption={vi.fn()}
      onRetagVlm={vi.fn()}
      editModeOpen={editOpen}
      onToggleEditMode={() => setEditOpen((v) => !v)}
      compareMode={compareMode}
      onSetCompareMode={setCompareMode}
      allowInPlaceXmp={false}
      onOpenCloudApproval={vi.fn()}
    />
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Milestone 4 Parametric Edits, XMP Export & Opt-In Cloud UI', () => {
  it('CloudApprovalModal displays estimate/EXIF-stripped badge, blocks offline/unconfigured, and approves with user_confirmed: true', async () => {
    const estSpy = vi
      .spyOn(apiClient, 'estimateCloud')
      .mockResolvedValueOnce(makeEstimate({ offline_mode: true }))
      .mockResolvedValueOnce(makeEstimate({ api_key_configured: false }))
      .mockResolvedValueOnce(makeEstimate());

    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 88,
      job_id: 404,
      status: 'queued',
      expires_at: '2026-12-18T15:45:00Z',
      estimated_cost_usd: 0.0153,
      model_id: 'gemini-4-neon',
      proxy_tier: 'vlm_1024',
      max_proxy_long_edge: 1024,
    });

    const launch = { operationType: 'cloud_edit_propose' as const, assets: [SAMPLE_ASSET] };

    // 1. Offline mode blocks approval
    const { rerender } = render(<CloudApprovalModal launch={launch} onClose={vi.fn()} />);

    expect(await screen.findByTestId('cloud-privacy-badge')).toHaveTextContent(
      /Resized preview only · GPS & camera info stripped/i,
    );
    expect(await screen.findByTestId('cloud-blocked-warning')).toHaveTextContent(
      /Offline Mode is ON/i,
    );
    expect(screen.getByRole('button', { name: /Approve & Send to Cloud/i })).toBeDisabled();

    // 2. Missing API key blocks approval
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_edit_propose', assets: [SAMPLE_ASSET] }}
        onClose={vi.fn()}
      />,
    );
    expect(await screen.findByTestId('cloud-blocked-warning')).toHaveTextContent(
      /No Gemini API key saved/i,
    );
    expect(screen.getByRole('button', { name: /Approve & Send to Cloud/i })).toBeDisabled();

    // 3. Enabled estimate allows approval & sends user_confirmed: true
    rerender(
      <CloudApprovalModal
        launch={{ operationType: 'cloud_edit_propose', assets: [SAMPLE_ASSET] }}
        onClose={vi.fn()}
      />,
    );
    expect(await screen.findByTestId('cloud-estimated-cost')).toHaveTextContent('$0.0153');
    const confirmBtn = screen.getByRole('button', { name: /Approve & Send to Cloud/i });
    expect(confirmBtn).not.toBeDisabled();

    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_edit_propose',
          asset_ids: [701],
          model_id: 'gemini-4-neon',
          user_confirmed: true,
        }),
      );
    });
    expect(await screen.findByTestId('cloud-approval-success')).toHaveTextContent(/Approved \(#88\)/i);
    expect(estSpy).toHaveBeenCalledTimes(3);
  });

  it('CloudApprovalModal defaults Nano Banana 3 output resolution to 4K while keeping 1K/2K/4K selectable and honoring initialOutputResolution', async () => {
    const estSpy = vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue(
      makeEstimate({
        operation_type: 'cloud_cleanup_nano',
        model_id: 'gemini-nano-banana-3',
        proxy_tier: 'loupe_2560',
        max_proxy_long_edge: 2560,
        estimated_cost_usd: 0.1165,
        pricing_note: 'gemini-nano-banana-3 @ 4K ($0.1130/image)',
      }),
    );
    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 99,
      job_id: 405,
      status: 'approved',
      expires_at: '2026-12-18T15:45:00Z',
      estimated_cost_usd: 0.1165,
      model_id: 'gemini-nano-banana-3',
      proxy_tier: 'loupe_2560',
      max_proxy_long_edge: 2560,
    });

    const { rerender } = render(
      <CloudApprovalModal
        launch={{
          operationType: 'cloud_cleanup_nano',
          assets: [SAMPLE_ASSET],
          instruction: 'Remove power line',
        }}
        onClose={vi.fn()}
      />,
    );

    const resSelect = (await screen.findByLabelText('Output resolution')) as HTMLSelectElement;
    expect(resSelect.value).toBe('4K');
    expect(Array.from(resSelect.options).map((o) => o.value)).toEqual(['1K', '2K', '4K']);

    await waitFor(() => {
      expect(estSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          output_resolution: '4K',
        }),
      );
    });

    // User can still switch down to 1K or 2K and back to 4K
    fireEvent.change(resSelect, { target: { value: '1K' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          output_resolution: '1K',
        }),
      );
    });

    fireEvent.change(resSelect, { target: { value: '4K' } });
    await waitFor(() => {
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          output_resolution: '4K',
        }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /Approve & Send to Cloud/i }));
    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          output_resolution: '4K',
          user_confirmed: true,
        }),
      );
    });

    // Explicit initialOutputResolution overrides the 4K default
    rerender(
      <CloudApprovalModal
        launch={{
          operationType: 'cloud_cleanup_nano',
          assets: [SAMPLE_ASSET],
          instruction: 'Remove power line',
          initialOutputResolution: '2K',
        }}
        onClose={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect((screen.getByLabelText('Output resolution') as HTMLSelectElement).value).toBe('2K');
      expect(estSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          output_resolution: '2K',
        }),
      );
    });
  });

  it('Loupe e shortcut opens Parametric Edit Panel, saves/reverts edits, and opens XmpExportModal defaulting to export_bundle', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 701,
      active_stack: null,
      stack_history: [],
      proposals: [
        {
          id: 12,
          asset_id: 701,
          track: 'generative_cleanup',
          source: 'gemini_cloud',
          title: 'Remove Power Line',
          status: 'proposed',
          model_id: 'gemini-4-neon',
          rationale: 'Power line crosses the sky on the left edge.',
          cleanup_instruction: 'Remove power line on upper left sky',
          target_bbox: { x: 0.05, y: 0.1, w: 0.3, h: 0.15 },
          created_at: '2026-12-18T15:09:00Z',
        },
      ],
      variants: SAMPLE_DETAIL.variants ?? [],
      shadow_xmp_exists: false,
    });

    const saveSpy = vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 1,
      asset_id: 701,
      version: 1,
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.7, straighten_deg: 2.5 },
      source: 'user',
      is_active: true,
      created_at: '2026-12-18T15:10:00Z',
    });

    const revertSpy = vi.spyOn(apiClient, 'revertAssetEdits').mockResolvedValue({
      active_stack: null,
    });

    const exportSpy = vi.spyOn(apiClient, 'exportXmp').mockResolvedValue({
      exported_count: 1,
      output_dir: '/tmp/exports',
      files: ['/tmp/exports/DSC_701.xmp'],
      skipped_foreign: [],
    });

    render(<LoupeEditAndCompareHarness />);

    expect(screen.queryByTestId('loupe-edit-panel')).not.toBeInTheDocument();

    // Press 'e' to open Parametric Edit Panel
    fireEvent.keyDown(window, { key: 'e' });
    expect(await screen.findByTestId('loupe-edit-panel')).toBeInTheDocument();
    expect(await screen.findByText('Remove Power Line')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Run AI Distraction Cleanup/i })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Exposure'), { target: { value: '0.7' } });
    fireEvent.change(screen.getByLabelText('Straighten'), { target: { value: '2.5' } });

    fireEvent.click(screen.getByRole('button', { name: /Save Edit/i }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(701, {
        recipe: expect.objectContaining({
          exposure_ev: 0.7,
          straighten_deg: 2.5,
        }),
      });
    });

    fireEvent.click(screen.getByRole('button', { name: /Revert/i }));
    await waitFor(() => {
      expect(revertSpy).toHaveBeenCalledWith(701, null);
    });

    // Open XMP Export Modal — must default to export_bundle
    fireEvent.click(screen.getByRole('button', { name: /Export \.xmp/i }));
    const modal = await screen.findByTestId('xmp-export-modal');
    expect(modal).toHaveTextContent(/Your photo folders stay 100% untouched/i);
    expect((screen.getByLabelText('XMP Export Mode') as HTMLSelectElement).value).toBe(
      'export_bundle',
    );

    fireEvent.submit(modal.querySelector('form')!);
    await waitFor(() => {
      expect(exportSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          asset_ids: [701],
          mode: 'export_bundle',
          naming_style: 'standard_stem',
          confirm_in_place: false,
        }),
      );
    });
    expect(await screen.findByTestId('xmp-export-success')).toHaveTextContent(
      /Exported 1 \.xmp sidecar file/i,
    );
  });

  it('Loupe Edit Panel shows visible error banner when saveAssetEdits or revertAssetEdits fails, then clears on success', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 701,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 0,
      ready: false,
      min_edits_recommended: 5,
      median_recipe: null,
      style_summary: '',
      top_luts: [],
    });

    const saveSpy = vi
      .spyOn(apiClient, 'saveAssetEdits')
      .mockRejectedValueOnce(new ApiError(403, 'Invalid or missing CSRF token'))
      .mockResolvedValueOnce({
        id: 2,
        asset_id: 701,
        version: 1,
        recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.5 },
        source: 'user',
        is_active: true,
        created_at: '2026-12-20T01:05:00Z',
      });

    vi.spyOn(apiClient, 'revertAssetEdits').mockRejectedValueOnce(
      new ApiError(500, 'Catalog database is locked'),
    );

    render(<LoupeEditAndCompareHarness />);

    fireEvent.keyDown(window, { key: 'e' });
    expect(await screen.findByTestId('loupe-edit-panel')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Exposure'), { target: { value: '0.5' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Edit/i }));

    const saveErrBanner = await screen.findByTestId('loupe-edit-error');
    expect(saveErrBanner).toHaveAttribute('role', 'alert');
    expect(saveErrBanner).toHaveTextContent(
      /Could not save edits: Invalid or missing CSRF token/i,
    );
    expect(screen.getByRole('button', { name: /Save Edit/i })).not.toBeDisabled();

    // Revert failure also renders visible error
    fireEvent.click(screen.getByRole('button', { name: /Revert/i }));
    await waitFor(() => {
      expect(screen.getByTestId('loupe-edit-error')).toHaveTextContent(
        /Could not revert edits: Catalog database is locked/i,
      );
    });

    // Subsequent successful save clears error banner and shows notice
    fireEvent.click(screen.getByRole('button', { name: /Save Edit/i }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledTimes(2);
      expect(screen.queryByTestId('loupe-edit-error')).not.toBeInTheDocument();
      expect(screen.getByText('Saved edit v1')).toBeInTheDocument();
    });
  });

  it('Loupe \\ shortcut toggles BeforeAfterSlider comparing Original vs Nano Banana 3 variant', async () => {
    render(<LoupeEditAndCompareHarness />);

    expect(screen.getByTestId('variant-mode-switcher')).toBeInTheDocument();
    expect(screen.queryByTestId('before-after-slider')).not.toBeInTheDocument();

    // Press '\' to enter split comparison mode
    fireEvent.keyDown(window, { key: '\\' });

    expect(await screen.findByTestId('before-after-slider')).toBeInTheDocument();
    const range = screen.getByLabelText('Before and after split position') as HTMLInputElement;
    expect(range.value).toBe('50');

    fireEvent.change(range, { target: { value: '75' } });
    expect(screen.getByTestId('before-after-clip')).toHaveStyle({
      clipPath: 'inset(0 25% 0 0)',
    });
  });

  it('Settings Cloud AI tab loads and renders Monthly Spend & Usage Ledger from /api/cloud/ledger', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 5,
      settings: {
        offline_mode: 'false',
        cloud_model_reasoning: 'gemini-4-neon',
        cloud_model_image: 'gemini-nano-banana-3',
        cloud_monthly_budget_usd: '25.0',
      },
      secrets: {
        gemini_api_key: { configured: true, hint: 'AIza...88K' },
      },
      hardware_profile: {
        cpu_cores: 24,
        ram_gib: 61,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 2400,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/reference/geonames.db',
      place_count: 800000,
      has_landmarks: true,
    });
    const ledgerSpy = vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0.0657,
      monthly_budget_usd: 25.0,
      total_calls: 2,
      blocked_calls: 1,
      entries: [
        {
          id: 1,
          created_at: '2026-12-18T14:55:00Z',
          operation_type: 'cloud_cleanup_nano',
          model_id: 'gemini-nano-banana-3',
          input_tokens: 1200,
          output_tokens: 800,
          proxy_width: 2560,
          proxy_height: 1707,
          estimated_cost_usd: 0.0504,
          status: 'succeeded',
        },
        {
          id: 2,
          created_at: '2026-12-18T14:59:00Z',
          operation_type: 'cloud_edit_propose',
          model_id: 'gemini-4-neon',
          input_tokens: 0,
          output_tokens: 0,
          proxy_width: 1024,
          proxy_height: 683,
          estimated_cost_usd: 0,
          status: 'blocked_offline',
          error_message: 'Offline mode active',
        },
      ],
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

    const ledgerCard = await screen.findByTestId('cloud-spend-ledger');
    await waitFor(() => {
      expect(ledgerSpy).toHaveBeenCalledWith(50);
      expect(ledgerCard).toHaveTextContent('$0.0657 / $25.00');
      expect(ledgerCard).toHaveTextContent('Remove Distraction');
      expect(ledgerCard).toHaveTextContent('Blocked (Offline Mode)');
    });
  });
});
