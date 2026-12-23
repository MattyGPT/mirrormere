import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient } from '../../api/client';
import {
  type ActiveCloudJobOut,
  type AssetDetail,
  type AssetEditsResponse,
  type AssetSummary,
  type CloudEstimateResponse,
  type CloudProvider,
  DEFAULT_PARAMETRIC_RECIPE,
} from '../../api/types';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
  type CloudApprovalResult,
} from '../../components/CloudApprovalModal';
import { SaveVersionModal } from '../../components/SaveVersionModal';
import { LoupeView } from '../LoupeView';

const SAMPLE_ASSET: AssetSummary = {
  id: 812,
  library_id: 1,
  rel_path: '2025/Holidays/DSC_0812.JPG',
  filename: 'DSC_0812.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2025-12-24T20:15:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Seattle',
  scene_summary: 'Warm indoor holiday portrait by tree lights',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/812.webp',
  grid_url: '/media/grid/812.webp',
};

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_ASSET,
  loupe_url: '/media/loupe/812.webp',
  original_url: '/media/original/812.jpg',
  live_video_url: null,
  byte_size: 8_400_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  variants: [],
};

function makeEstimate(overrides: Partial<CloudEstimateResponse> = {}): CloudEstimateResponse {
  return {
    operation_type: 'cloud_edit_propose',
    provider: 'gemini',
    provider_label: 'Google Gemini',
    model_id: 'gemini-4-neon',
    asset_count: 1,
    asset_ids: [812],
    proxy_tier: 'vlm_1024',
    max_proxy_long_edge: 1024,
    estimated_payload_mb: 0.16,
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
    pricing_note: 'Google Gemini · gemini-4-neon ($3.00/1M input, $15.00/1M output)',
    ...overrides,
  };
}

function makeEditsResponse(overrides: Partial<AssetEditsResponse> = {}): AssetEditsResponse {
  return {
    asset_id: 812,
    active_stack: null,
    stack_history: [],
    proposals: [],
    variants: [],
    shadow_xmp_exists: false,
    active_cloud_jobs: [],
    ...overrides,
  };
}

function LoupeWithCloudModalHarness({
  cloudProvider = 'gemini',
}: {
  cloudProvider?: CloudProvider;
}) {
  const [launch, setLaunch] = useState<CloudApprovalLaunch | null>(null);
  const [lastApproval, setLastApproval] = useState<CloudApprovalResult | null>(null);

  return (
    <>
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
        editModeOpen={true}
        onToggleEditMode={vi.fn()}
        cloudProvider={cloudProvider}
        lastCloudApproval={lastApproval}
        onOpenCloudApproval={(nextLaunch) => setLaunch(nextLaunch)}
      />
      <CloudApprovalModal
        launch={launch}
        defaultCloudProvider={cloudProvider}
        geminiConfigured={true}
        openAiCompatConfigured={true}
        openAiCompatModel="gpt-4.1-mini"
        onClose={() => setLaunch(null)}
        onApproved={(approved) => setLastApproval(approved)}
      />
    </>
  );
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Guided Cloud Edits, Live Processing State & Save New Version', () => {
  it('shows live processing banners and disables buttons while active_cloud_jobs run, then auto-refreshes edits when cleared', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    const activeJobs: ActiveCloudJobOut[] = [
      {
        job_id: 901,
        job_type: 'cloud_edit_propose',
        status: 'running',
        provider: 'gemini',
        model_id: 'gemini-4-neon',
        instruction_prompt: 'Warm Portrait',
        created_at: '2026-12-20T00:00:00Z',
        started_at: '2026-12-20T00:00:02Z',
      },
      {
        job_id: 902,
        job_type: 'cloud_cleanup_nano',
        status: 'queued',
        provider: 'gemini',
        model_id: 'gemini-nano-banana-3',
        instruction_prompt: 'Soften harsh glare',
        created_at: '2026-12-20T00:00:03Z',
        started_at: null,
      },
    ];

    const getEditsSpy = vi
      .spyOn(apiClient, 'getAssetEdits')
      .mockResolvedValueOnce(makeEditsResponse({ active_cloud_jobs: activeJobs }))
      .mockResolvedValueOnce(
        makeEditsResponse({
          active_cloud_jobs: [],
          proposals: [
            {
              id: 55,
              asset_id: 812,
              track: 'parametric',
              source: 'gemini',
              title: 'Balanced Festive Candid',
              status: 'proposed',
              model_id: 'gemini-4-neon',
              rationale: 'Warmer skin tones and lifted indoor shadows.',
              recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.35, shadows: 24 },
              created_at: '2026-12-20T00:00:10Z',
            },
          ],
          variants: [
            {
              id: 77,
              asset_id: 812,
              variant_type: 'generative_cleanup',
              model_id: 'gemini-nano-banana-3',
              prompt_text: 'Soften harsh glare',
              width: 2048,
              height: 1365,
              byte_size: 1_240_000,
              is_active: true,
              variant_url: '/media/variant/77',
              created_at: '2026-12-20T00:00:11Z',
            },
          ],
        }),
      );
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 0,
      ready: false,
      min_edits_recommended: 5,
      median_recipe: null,
      style_summary: '',
      top_luts: [],
    });

    const pollSpy = vi
      .spyOn(apiClient, 'getAssetCloudJobs')
      .mockResolvedValueOnce(activeJobs)
      .mockResolvedValueOnce([]);

    render(<LoupeWithCloudModalHarness cloudProvider="gemini" />);

    const proposeBanner = await screen.findByTestId('cloud-propose-active-banner');
    expect(proposeBanner).toHaveTextContent(
      /Google Gemini is analyzing this photo and will return with edit suggestions shortly/i,
    );
    expect(screen.getByTestId('suggest-edits-btn')).toBeDisabled();
    expect(screen.getByTestId('suggest-edits-btn')).toHaveTextContent(/Analyzing photo/i);

    const cleanupBanner = screen.getByTestId('cloud-cleanup-active-banner');
    expect(cleanupBanner).toHaveTextContent(/Nano Banana 3 is creating your edited version/i);
    expect(screen.getByTestId('cleanup-submit-btn')).toBeDisabled();

    // First poll still active -> banners remain
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    expect(pollSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('cloud-propose-active-banner')).toBeInTheDocument();

    // Second poll clears active jobs -> triggers getAssetEdits refresh & shows returned proposal + variant
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });

    await waitFor(() => {
      expect(getEditsSpy).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText('Balanced Festive Candid')).toBeInTheDocument();
    expect(screen.queryByTestId('cloud-propose-active-banner')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cloud-cleanup-active-banner')).not.toBeInTheDocument();
    expect(screen.getByTestId('suggest-edits-btn')).not.toBeDisabled();
    expect(screen.getByTestId('saved-version-77')).toHaveTextContent('AI Cleanup');

    // Polling stops once active_cloud_jobs is empty
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(pollSpy).toHaveBeenCalledTimes(2);
  });

  it('passes quick-intent chip + freeform instructionPrompt into CloudApprovalModal, deduplicates provider label, and handles 409 conflict cleanly', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue(makeEditsResponse());
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 0,
      ready: false,
      min_edits_recommended: 5,
      median_recipe: null,
      style_summary: '',
      top_luts: [],
    });

    const estSpy = vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue(
      makeEstimate({
        provider: 'gemini',
        provider_label: 'Google Gemini',
        pricing_note: 'Google Gemini · gemini-4-neon ($3.00/1M input, $15.00/1M output)',
      }),
    );

    const approveSpy = vi
      .spyOn(apiClient, 'approveCloud')
      .mockRejectedValueOnce(
        new ApiError(409, 'A cloud edit request is already running for this photo.'),
      )
      .mockResolvedValueOnce({
        approval_id: 201,
        job_id: 999,
        status: 'queued',
        expires_at: '2026-12-20T01:00:00Z',
        estimated_cost_usd: 0.0153,
        model_id: 'gemini-4-neon',
        proxy_tier: 'vlm_1024',
        max_proxy_long_edge: 1024,
        provider: 'gemini',
      });

    render(<LoupeWithCloudModalHarness cloudProvider="gemini" />);

    expect(screen.getByTestId('suggest-edits-btn')).toHaveTextContent(
      'Suggest Edits with Google Gemini',
    );

    // Click quick-intent chip + type freeform custom direction
    fireEvent.click(screen.getByTestId('guided-look-chip-warm-portrait'));
    fireEvent.change(screen.getByTestId('guided-look-input'), {
      target: { value: 'lift shadows, tighter crop' },
    });

    fireEvent.click(screen.getByTestId('suggest-edits-btn'));

    const modal = await screen.findByTestId('cloud-approval-modal');
    expect(within(modal).getByTestId('cloud-requested-look-preview')).toHaveTextContent(
      /Requested Look \/ Direction/i,
    );
    expect(within(modal).getByTestId('cloud-requested-look-preview')).toHaveTextContent(
      'Warm Portrait: lift shadows, tighter crop',
    );

    await waitFor(() => {
      expect(estSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_edit_propose',
          asset_ids: [812],
          instruction_prompt: 'Warm Portrait: lift shadows, tighter crop',
        }),
      );
    });

    // Footer pricing note MUST NOT duplicate "Google Gemini · Google Gemini"
    const pricingNote = await within(modal).findByTestId('cloud-estimate-pricing-note');
    expect(pricingNote.textContent).toBe(
      'Google Gemini · gemini-4-neon ($3.00/1M input, $15.00/1M output)',
    );
    expect(pricingNote.textContent).not.toContain('Google Gemini · Google Gemini');

    // First approve returns 409 -> friendly notice, not ugly error
    fireEvent.click(within(modal).getByRole('button', { name: /Approve & Send to Cloud/i }));
    const conflictNotice = await within(modal).findByTestId('cloud-conflict-notice');
    expect(conflictNotice).toHaveTextContent(
      /A cloud edit request is already running for this photo/i,
    );

    // Reopen modal and approve cleanly -> optimistic live processing banner appears immediately
    fireEvent.click(within(modal).getByRole('button', { name: /Cancel/i }));
    fireEvent.click(screen.getByTestId('suggest-edits-btn'));
    const modal2 = await screen.findByTestId('cloud-approval-modal');
    await within(modal2).findByTestId('cloud-estimated-cost');
    fireEvent.click(within(modal2).getByRole('button', { name: /Approve & Send to Cloud/i }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_edit_propose',
          instruction_prompt: 'Warm Portrait: lift shadows, tighter crop',
          user_confirmed: true,
        }),
      );
    });

    expect(await screen.findByTestId('cloud-propose-active-banner')).toHaveTextContent(
      /Google Gemini is analyzing this photo/i,
    );
  });

  it('uses provider-aware Suggest Edits label for OpenAI-Compatible', () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue(makeEditsResponse());
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 0,
      ready: false,
      min_edits_recommended: 5,
      median_recipe: null,
      style_summary: '',
      top_luts: [],
    });

    render(<LoupeWithCloudModalHarness cloudProvider="openai_compat" />);
    expect(screen.getByTestId('suggest-edits-btn')).toHaveTextContent(
      'Suggest Edits with OpenAI-Compatible',
    );
  });

  it('SaveVersionModal defaults to alongside_original, supports managed_variant/custom_folder/replace_original with confirmation, and displays software_tag + Download Copy', async () => {
    const ensureSaved = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn();

    const renderSpy = vi
      .spyOn(apiClient, 'renderAssetVersion')
      .mockImplementation(async (_assetId, req) => ({
        variant: {
          id: 501,
          asset_id: 812,
          variant_type: 'rendered_export',
          model_id: 'mirrormere-darkroom',
          prompt_text: req.label ?? 'Edited Version',
          width: 4800,
          height: 3200,
          byte_size: 4_120_000,
          is_active: true,
          variant_url: '/media/variant/501',
          created_at: '2026-12-20T00:05:00Z',
        },
        saved_path:
          req.destination === 'replace_original'
            ? '/photos/2025/Holidays/DSC_0812.JPG'
            : req.destination === 'custom_folder'
              ? `${req.export_dir}/DSC_0812_Mirrormere.jpg`
              : req.destination === 'alongside_original'
                ? '/photos/2025/Holidays/DSC_0812_Mirrormere.jpg'
                : '/data/variants/812/DSC_0812_Mirrormere.jpg',
        filename:
          req.destination === 'replace_original' ? 'DSC_0812.JPG' : 'DSC_0812_Mirrormere.jpg',
        destination: req.destination,
        format: req.format,
        width: 4800,
        height: 3200,
        byte_size: 4_120_000,
        software_tag: 'DxO PhotoLab 8; Mirrormere',
        backup_path:
          req.destination === 'replace_original'
            ? '/data/replaced_originals/812/abc123def456_DSC_0812.JPG'
            : null,
      }));

    vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'selected',
      path: '/mnt/exports/HolidayPrints',
      suggested_name: 'HolidayPrints',
      backend: 'zenity',
    });

    render(
      <SaveVersionModal
        open={true}
        assetId={812}
        assetFilename="DSC_0812.JPG"
        defaultLabel="Balanced Festive Candid"
        hasUnsavedEdits={true}
        onEnsureEditsSaved={ensureSaved}
        onSaved={onSaved}
        onClose={vi.fn()}
      />,
    );

    const modal = screen.getByTestId('save-version-modal');
    expect(within(modal).getByTestId('save-version-reassurance')).toHaveTextContent(
      /Your original photo is never overwritten/i,
    );
    expect(
      (within(modal).getByTestId('save-version-label-input') as HTMLInputElement).value,
    ).toBe('Balanced Festive Candid');
    expect(within(modal).getByTestId('save-version-exif-checkbox')).toBeChecked();

    // Default selected option is "Create new file next to original" (alongside_original)
    const alongsideCard = within(modal).getByTestId('save-dest-alongside_original');
    expect(alongsideCard).toHaveTextContent('Default');
    expect(alongsideCard.querySelector('input[type="radio"]')).toBeChecked();

    // 1. Submit alongside_original (default)
    fireEvent.click(within(modal).getByTestId('save-version-submit-btn'));
    await waitFor(() => {
      expect(ensureSaved).toHaveBeenCalledTimes(1);
      expect(renderSpy).toHaveBeenLastCalledWith(812, {
        destination: 'alongside_original',
        format: 'jpeg',
        quality: 95,
        label: 'Balanced Festive Candid',
        export_dir: undefined,
        append_mirrormere_exif: true,
      });
    });

    const successBanner = await within(modal).findByTestId('save-version-success');
    expect(successBanner).toHaveTextContent('Saved DSC_0812_Mirrormere.jpg');
    expect(within(modal).getByTestId('save-version-software-tag')).toHaveTextContent(
      'DxO PhotoLab 8; Mirrormere',
    );
    expect(within(modal).getByTestId('save-version-download-link')).toHaveAttribute(
      'href',
      '/api/variants/501/download',
    );
    expect(onSaved).toHaveBeenCalledTimes(1);

    // 2. Switch to managed_variant + PNG and submit
    fireEvent.click(
      within(modal)
        .getByTestId('save-dest-managed_variant')
        .querySelector('input[type="radio"]')!,
    );
    fireEvent.click(within(modal).getByTestId('save-version-format-png'));
    fireEvent.click(within(modal).getByTestId('save-version-submit-btn'));
    await waitFor(() => {
      expect(renderSpy).toHaveBeenLastCalledWith(812, {
        destination: 'managed_variant',
        format: 'png',
        quality: undefined,
        label: 'Balanced Festive Candid',
        export_dir: undefined,
        append_mirrormere_exif: true,
      });
    });

    // 3. Switch to custom_folder, pick directory via Browse…, switch to WebP, and submit
    fireEvent.click(
      within(modal)
        .getByTestId('save-dest-custom_folder')
        .querySelector('input[type="radio"]')!,
    );
    expect(within(modal).getByTestId('save-version-submit-btn')).toBeDisabled();

    fireEvent.click(within(modal).getByTestId('save-version-browse-btn'));
    await waitFor(() => {
      expect(
        (within(modal).getByTestId('save-version-export-dir-input') as HTMLInputElement).value,
      ).toBe('/mnt/exports/HolidayPrints');
    });

    fireEvent.click(within(modal).getByTestId('save-version-format-webp'));
    fireEvent.click(within(modal).getByTestId('save-version-submit-btn'));
    await waitFor(() => {
      expect(renderSpy).toHaveBeenLastCalledWith(812, {
        destination: 'custom_folder',
        format: 'webp',
        quality: 95,
        label: 'Balanced Festive Candid',
        export_dir: '/mnt/exports/HolidayPrints',
        append_mirrormere_exif: true,
      });
    });

    // 4. Switch to replace_original -> amber warning banner, format locked to JPEG, explicit checkbox required
    fireEvent.click(
      within(modal)
        .getByTestId('save-dest-replace_original')
        .querySelector('input[type="radio"]')!,
    );
    expect(within(modal).queryByTestId('save-version-reassurance')).not.toBeInTheDocument();
    expect(within(modal).getByTestId('save-version-replace-warning')).toHaveTextContent(
      /Replaces DSC_0812\.JPG on disk.*lossless safety backup/i,
    );
    expect(within(modal).getByTestId('save-version-format-locked-note')).toHaveTextContent(
      'Matches original format (JPEG)',
    );
    expect(within(modal).getByTestId('save-version-format-png')).toBeDisabled();
    expect(within(modal).getByTestId('save-version-format-webp')).toBeDisabled();

    const submitBtn = within(modal).getByTestId('save-version-submit-btn');
    expect(submitBtn).toHaveTextContent('Replace Original File');
    expect(submitBtn).toBeDisabled();

    // Check explicit confirmation checkbox -> enables submit and sends confirm_replace_original: true
    fireEvent.click(within(modal).getByTestId('save-version-confirm-replace-checkbox'));
    expect(submitBtn).not.toBeDisabled();
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(renderSpy).toHaveBeenLastCalledWith(812, {
        destination: 'replace_original',
        format: 'jpeg',
        quality: 95,
        label: 'Balanced Festive Candid',
        export_dir: undefined,
        append_mirrormere_exif: true,
        confirm_replace_original: true,
      });
    });

    expect(await within(modal).findByTestId('save-version-success')).toHaveTextContent(
      'Replaced DSC_0812.JPG',
    );
    expect(within(modal).getByTestId('save-version-backup-path')).toHaveTextContent(
      'abc123def456_DSC_0812.JPG',
    );
  });

  it('SaveVersionModal disables Replace original file for RAW and HEIC originals with clear explanation', () => {
    const { rerender } = render(
      <SaveVersionModal
        open={true}
        assetId={813}
        assetFilename="DSC09912.ARW"
        onClose={vi.fn()}
      />,
    );

    const replaceCard = screen.getByTestId('save-dest-replace_original');
    expect(replaceCard.querySelector('input[type="radio"]')).toBeDisabled();
    expect(screen.getByTestId('save-dest-replace-disabled-reason')).toHaveTextContent(
      /RAW\/HEIC originals cannot be replaced in-place/i,
    );

    rerender(
      <SaveVersionModal
        open={true}
        assetId={814}
        assetFilename="IMG_4021.HEIC"
        onClose={vi.fn()}
      />,
    );
    expect(
      screen.getByTestId('save-dest-replace_original').querySelector('input[type="radio"]'),
    ).toBeDisabled();
  });

  it('LoupeView surfaces Save New Version… next to applied suggestion, prefills label, and updates Saved Versions strip with Download link', async () => {
    const initialProposal = {
      id: 61,
      asset_id: 812,
      track: 'parametric',
      source: 'gemini',
      title: 'Balanced Festive Candid',
      status: 'proposed',
      rationale: 'Lift indoor shadows gently.',
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.4 },
      created_at: '2026-12-20T00:01:00Z',
    };
    const renderedVariant = {
      id: 605,
      asset_id: 812,
      variant_type: 'rendered_export',
      model_id: 'mirrormere-darkroom',
      prompt_text: 'Balanced Festive Candid',
      width: 6000,
      height: 4000,
      byte_size: 5_200_000,
      is_active: true,
      variant_url: '/media/variant/605',
      created_at: '2026-12-20T00:03:00Z',
    };

    vi.spyOn(apiClient, 'getAssetEdits')
      .mockResolvedValueOnce(
        makeEditsResponse({
          proposals: [initialProposal],
        }),
      )
      .mockResolvedValueOnce(
        makeEditsResponse({
          proposals: [{ ...initialProposal, status: 'accepted' }],
          variants: [renderedVariant],
        }),
      );
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 0,
      ready: false,
      min_edits_recommended: 5,
      median_recipe: null,
      style_summary: '',
      top_luts: [],
    });
    vi.spyOn(apiClient, 'acceptEditProposal').mockResolvedValue({
      proposal: { ...initialProposal, status: 'accepted' },
      active_stack: {
        id: 10,
        asset_id: 812,
        version: 1,
        recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.4 },
        source: 'proposal',
        is_active: true,
        created_at: '2026-12-20T00:02:00Z',
      },
    });
    vi.spyOn(apiClient, 'renderAssetVersion').mockResolvedValue({
      variant: renderedVariant,
      saved_path: '/data/variants/812/DSC_0812_Mirrormere.jpg',
      filename: 'DSC_0812_Mirrormere.jpg',
      destination: 'managed_variant',
      format: 'jpeg',
      width: 6000,
      height: 4000,
      byte_size: 5_200_000,
      software_tag: 'DxO PhotoLab 8; Mirrormere',
    });

    render(<LoupeWithCloudModalHarness cloudProvider="gemini" />);

    expect(await screen.findByText('Balanced Festive Candid')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Apply Edit/i }));

    const proposalSaveBtn = await screen.findByTestId('proposal-save-version-61');
    fireEvent.click(proposalSaveBtn);

    const modal = await screen.findByTestId('save-version-modal');
    expect(
      (within(modal).getByTestId('save-version-label-input') as HTMLInputElement).value,
    ).toBe('Balanced Festive Candid');

    fireEvent.click(within(modal).getByTestId('save-version-submit-btn'));
    await within(modal).findByTestId('save-version-success');
    fireEvent.click(within(modal).getByRole('button', { name: /Done/i }));

    const savedCard = await screen.findByTestId('saved-version-605');
    expect(savedCard).toHaveTextContent('Edited Version');
    expect(savedCard).toHaveTextContent('Balanced Festive Candid');
    expect(screen.getByTestId('download-variant-605')).toHaveAttribute(
      'href',
      '/api/variants/605/download',
    );

    // Viewing or split-comparing a rendered_export variant must NOT double-apply CSS filter/transform
    fireEvent.click(within(savedCard).getByRole('button', { name: /^View$/i }));
    const viewedImg = screen.getByAltText('DSC_0812.JPG') as HTMLImageElement;
    expect(viewedImg.getAttribute('src')).toBe('/media/variant/605');
    expect(viewedImg.style.filter).toBe('');

    fireEvent.click(within(savedCard).getByRole('button', { name: /Compare/i }));
    const slider = await screen.findByTestId('before-after-slider');
    for (const img of slider.querySelectorAll('img')) {
      expect((img as HTMLImageElement).style.filter).toBe('');
    }
  });
});
