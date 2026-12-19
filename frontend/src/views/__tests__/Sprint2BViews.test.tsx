import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import {
  type AssetDetail,
  type AssetSummary,
  DEFAULT_PARAMETRIC_RECIPE,
  type PhotoBookDetailOut,
} from '../../api/types';
import { AskDrawer } from '../../components/AskDrawer';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
} from '../../components/CloudApprovalModal';
import { useVimRouter } from '../../keyboard/useVimRouter';
import { ThemeProvider } from '../../theme/ThemeProvider';
import {
  formatCloudOperation,
  formatJobType,
  formatLaneLabel,
} from '../../utils/labels';
import { LoupeView } from '../LoupeView';
import { PhotoBookView } from '../PhotoBookView';
import { SettingsView } from '../SettingsView';
import { TimelineView } from '../TimelineView';

const SAMPLE_PHOTO: AssetSummary = {
  id: 801,
  library_id: 1,
  rel_path: '2025/Coast/DSC_801.JPG',
  filename: 'DSC_801.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2025-07-12T18:45:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: true,
  location_short: 'Big Sur, California',
  scene_summary: 'Golden hour cliffs above the ocean',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/801.webp',
  grid_url: '/media/grid/801.webp',
};

const SAMPLE_PHOTO_DETAIL: AssetDetail = {
  ...SAMPLE_PHOTO,
  loupe_url: '/media/loupe/801.webp',
  original_url: '/media/original/801.jpg',
  live_video_url: null,
  byte_size: 5_100_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  available_masks: [],
};

const SAMPLE_VIDEO: AssetSummary = {
  id: 802,
  library_id: 1,
  rel_path: '2025/Party/VID_802.MP4',
  filename: 'VID_802.MP4',
  media_type: 'video',
  width: 3840,
  height: 2160,
  aspect_ratio: 16 / 9,
  captured_at: '2025-07-14T20:10:00Z',
  rating: 4,
  flag: 'none',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Portland, Oregon',
  scene_summary: 'Birthday candles around dinner table',
  blurhash_or_color: '#1f2335',
  micro_url: '/media/micro/802.webp',
  grid_url: '/media/grid/802.webp',
  duration_sec: 120,
  video_sprite_url: '/media/sprite/802.webp',
  video_sprite_meta: {
    cols: 4,
    rows: 3,
    frame_count: 12,
    frame_width: 160,
    frame_height: 90,
    duration_sec: 120,
  },
  matched_timestamp_sec: 42,
};

const SAMPLE_VIDEO_DETAIL: AssetDetail = {
  ...SAMPLE_VIDEO,
  loupe_url: '/media/loupe/802.mp4',
  original_url: '/media/original/802.mp4',
  live_video_url: null,
  byte_size: 48_000_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  video_intelligence: {
    asset_id: 802,
    sprite_url: '/media/sprite/802.webp',
    sprite_meta: SAMPLE_VIDEO.video_sprite_meta ?? null,
    keyframes: [
      { id: 1, asset_id: 802, timestamp_sec: 15, thumb_url: '/media/kf/802_15.webp' },
      { id: 2, asset_id: 802, timestamp_sec: 42, thumb_url: '/media/kf/802_42.webp' },
    ],
    transcript_segments: [
      {
        id: 101,
        asset_id: 802,
        start_sec: 12,
        end_sec: 16,
        text: 'Gather around everyone!',
        language: 'en',
      },
      {
        id: 102,
        asset_id: 802,
        start_sec: 42,
        end_sec: 46,
        text: 'happy birthday!',
        language: 'en',
      },
    ],
  },
};

const SAMPLE_BOOK: PhotoBookDetailOut = {
  id: 12,
  title: 'Pacific Coast 2025',
  subtitle: 'Summer road trip',
  page_width_mm: 280,
  page_height_mm: 216,
  bleed_mm: 3,
  min_print_dpi: 240,
  source_collection_id: null,
  narrative_arc_summary: 'Coastal cliffs and redwood trails.',
  spread_count: 1,
  slot_count: 1,
  dpi_warning_count: 0,
  cover_url: '/media/grid/801.webp',
  created_at: '2026-12-18T20:00:00Z',
  updated_at: '2026-12-18T20:00:00Z',
  spreads: [
    {
      id: 121,
      book_id: 12,
      spread_index: 0,
      template: '1up_full_bleed',
      chapter_title: 'Cover',
      caption: 'Golden hour',
      dominant_palette: ['#1a1b26', '#e0af68'],
      has_dpi_warning: false,
      slots: [],
    },
  ],
};

function AskShortcutHarness({
  onOpenAsset,
}: {
  onOpenAsset: (assets: AssetSummary[], idx: number) => void;
}) {
  const [askOpen, setAskOpen] = useState(false);
  const [cloudLaunch, setCloudLaunch] = useState<CloudApprovalLaunch | null>(null);

  useVimRouter({
    mode: cloudLaunch ? 'settings' : askOpen ? 'ask' : 'grid',
    pipelineOpen: false,
    onToggleAsk: () => setAskOpen((v) => !v),
    onEscape: () => {
      if (cloudLaunch) setCloudLaunch(null);
      else if (askOpen) setAskOpen(false);
    },
  });

  return (
    <>
      <AskDrawer
        open={askOpen}
        onClose={() => setAskOpen(false)}
        onOpenAsset={onOpenAsset}
        onOpenCloudApproval={setCloudLaunch}
      />
      <CloudApprovalModal launch={cloudLaunch} onClose={() => setCloudLaunch(null)} />
    </>
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Sprint 2B Frontend Views & Interactions', () => {
  it('T2.3: AskDrawer opens with "a", sends POST /api/ask, renders cited photos, saves Smart Collection & creates Photo Book draft, and gates Cloud AI with CloudApprovalModal', async () => {
    const askSpy = vi
      .spyOn(apiClient, 'askMirrormere')
      .mockResolvedValueOnce({
        answer: 'Found 2 sharp highlights from your coastal trip.',
        provider_used: 'local',
        cited_assets: [SAMPLE_PHOTO, SAMPLE_VIDEO],
        proposed_collection: {
          name: 'Sharp Coastal Highlights',
          smart_query: {
            match: 'all',
            rules: [{ field: 'quality_sharpness', op: 'eq', value: 'sharp' }],
          },
        },
        proposed_book: {
          title: 'Pacific Coast Highlights',
          subtitle: '12 best moments',
          asset_ids: [801, 802],
        },
        tool_calls_summary: ['Searched library (2 matches)'],
      })
      .mockResolvedValueOnce({
        answer: 'Cloud AI curated your top golden-hour shots.',
        provider_used: 'cloud_gemini',
        cited_assets: [SAMPLE_PHOTO],
        proposed_collection: null,
        proposed_book: null,
        tool_calls_summary: ['Cloud reasoning pass'],
      });

    const createColSpy = vi.spyOn(apiClient, 'createCollection').mockResolvedValue({
      id: 44,
      name: 'Sharp Coastal Highlights',
      description: null,
      kind: 'smart',
      smart_query_json: {
        match: 'all',
        rules: [{ field: 'quality_sharpness', op: 'eq', value: 'sharp' }],
      },
      asset_count: 2,
      cover_urls: [],
      updated_at: '2026-12-18T21:00:00Z',
    });

    const createBookSpy = vi.spyOn(apiClient, 'createBook').mockResolvedValue({
      ...SAMPLE_BOOK,
      id: 77,
      title: 'Pacific Coast Highlights',
      subtitle: '12 best moments',
    });

    const estimateSpy = vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue({
      operation_type: 'cloud_ask',
      model_id: 'gemini-4-neon',
      asset_count: 0,
      asset_ids: [],
      proxy_tier: 'none',
      max_proxy_long_edge: 0,
      estimated_payload_mb: 0.01,
      estimated_input_tokens: 900,
      estimated_output_tokens: 350,
      estimated_cost_usd: 0.008,
      monthly_spent_usd: 0.5,
      monthly_budget_usd: 20,
      remaining_budget_usd: 19.5,
      would_exceed_budget: false,
      offline_mode: false,
      api_key_configured: true,
      exif_stripped: true,
      pricing_note: 'gemini-4-neon',
    });

    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 901,
      job_id: null,
      status: 'approved',
      expires_at: '2026-12-18T21:30:00Z',
      estimated_cost_usd: 0.008,
      model_id: 'gemini-4-neon',
      proxy_tier: 'none',
      max_proxy_long_edge: 0,
    });

    const onOpenAsset = vi.fn();
    render(<AskShortcutHarness onOpenAsset={onOpenAsset} />);

    // Open AskDrawer via 'a' shortcut
    expect(screen.queryByTestId('ask-drawer')).not.toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'a' });
    const drawer = await screen.findByTestId('ask-drawer');
    expect(drawer).toBeInTheDocument();
    expect(screen.getByTestId('ask-provider-local')).toHaveAttribute('aria-pressed', 'true');

    // Submit a question via input
    const input = screen.getByLabelText('Ask Mirrormere question');
    fireEvent.change(input, { target: { value: 'Sharpest photos from our last trip' } });
    fireEvent.submit(input.closest('form')!);

    await waitFor(() => {
      expect(askSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          question: 'Sharpest photos from our last trip',
          provider: 'local',
        }),
      );
    });

    // Cited photos & video render and open Loupe on click
    expect(
      await screen.findByText('Found 2 sharp highlights from your coastal trip.'),
    ).toBeInTheDocument();
    const citedVideoBtn = screen.getByTestId('ask-cited-asset-802');
    expect(citedVideoBtn).toHaveTextContent('00:42');
    fireEvent.click(citedVideoBtn);
    expect(onOpenAsset).toHaveBeenCalledWith([SAMPLE_PHOTO, SAMPLE_VIDEO], 1);

    // Click "Save as Smart Collection"
    fireEvent.click(screen.getByRole('button', { name: /Save as Smart Collection/i }));
    await waitFor(() => {
      expect(createColSpy).toHaveBeenCalledWith({
        name: 'Sharp Coastal Highlights',
        kind: 'smart',
        smart_query_json: {
          match: 'all',
          rules: [{ field: 'quality_sharpness', op: 'eq', value: 'sharp' }],
        },
      });
    });

    // Click "Create Photo Book Draft"
    fireEvent.click(screen.getByRole('button', { name: /Create Photo Book Draft/i }));
    await waitFor(() => {
      expect(createBookSpy).toHaveBeenCalledWith({
        title: 'Pacific Coast Highlights',
        subtitle: '12 best moments',
        asset_ids: [801, 802],
      });
    });

    // Switch to Cloud AI (Gemini) — gated by CloudApprovalModal (cloud_ask)
    fireEvent.click(screen.getByTestId('ask-provider-cloud'));
    fireEvent.change(input, { target: { value: 'Compare golden hour lighting' } });
    fireEvent.submit(input.closest('form')!);

    expect(await screen.findByTestId('cloud-approval-modal')).toBeInTheDocument();
    await waitFor(() => {
      expect(estimateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_ask',
          instruction: 'Compare golden hour lighting',
        }),
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /Approve & Send to Cloud/i }));
    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_ask',
          user_confirmed: true,
        }),
      );
      expect(askSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          question: 'Compare golden hour lighting',
          provider: 'cloud',
          approval_id: 901,
        }),
      );
    });
  });

  it('T1.3 & T2.4: Loupe Film Looks (GET /api/luts, Warm Portra + strength) and Selective Masks (POST /api/assets/{id}/masks/subject + exposure + ruby overlay) save into ParametricRecipe', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 801,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });

    const lutsSpy = vi.spyOn(apiClient, 'getLuts').mockResolvedValue({
      items: [
        {
          id: 'warm_portra',
          name: 'Warm Portra',
          description: 'Warm golden skin tones and gentle highlights',
          category: 'color_film',
          is_builtin: true,
          preview_swatches: ['#3d2b1f', '#c68b59', '#f2d398'],
        },
        {
          id: 'crisp_tri_x',
          name: 'Crisp Tri-X B&W',
          description: 'Classic high-contrast monochrome',
          category: 'bw_film',
          is_builtin: true,
          preview_swatches: ['#111111', '#777777', '#eeeeee'],
        },
      ],
    });

    const maskSpy = vi.spyOn(apiClient, 'generateAssetMask').mockResolvedValue({
      asset_id: 801,
      mask_type: 'subject',
      mask_url: '/media/mask/801/subject',
      width: 1024,
      height: 682,
      engine: 'local_seg_onnx',
      created_at: '2026-12-18T21:10:00Z',
    });

    const saveSpy = vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 5,
      asset_id: 801,
      version: 1,
      recipe: {
        ...DEFAULT_PARAMETRIC_RECIPE,
        lut_id: 'warm_portra',
        lut_strength: 0.75,
        masks: [
          {
            mask_type: 'subject',
            mask_url: '/media/mask/801/subject',
            invert: false,
            exposure_ev: 0.8,
            contrast: 0,
            temp_shift: 0,
            vibrance: 0,
          },
        ],
      },
      source: 'user',
      is_active: true,
      created_at: '2026-12-18T21:11:00Z',
    });

    render(
      <LoupeView
        summary={SAMPLE_PHOTO}
        detail={SAMPLE_PHOTO_DETAIL}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={true}
        editModeOpen={true}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onToggleEditMode={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    // Wait for Film Looks from GET /api/luts
    const warmPortraCard = await screen.findByTestId('lut-card-warm_portra');
    expect(lutsSpy).toHaveBeenCalledTimes(1);
    expect(warmPortraCard).toHaveTextContent('Warm Portra');

    // Select Warm Portra and set Look Strength to 75%
    fireEvent.click(warmPortraCard);
    const strengthSlider = await screen.findByLabelText('Look Strength');
    fireEvent.change(strengthSlider, { target: { value: '75' } });
    expect(screen.getByTestId('loupe-film-looks')).toHaveTextContent('75%');

    // Generate Subject mask via POST /api/assets/801/masks/subject
    fireEvent.click(screen.getByTestId('mask-create-subject'));
    await waitFor(() => {
      expect(maskSpy).toHaveBeenCalledWith(801, 'subject');
    });

    // Translucent ruby overlay appears and Subject Exposure slider adjusts mask
    expect(await screen.findByTestId('loupe-mask-ruby-overlay')).toBeInTheDocument();
    const subjectExposure = screen.getByLabelText('Subject Exposure');
    fireEvent.change(subjectExposure, { target: { value: '0.8' } });

    // Save Edit persists lut_id, lut_strength, and masks in ParametricRecipe
    fireEvent.click(screen.getByRole('button', { name: /Save Edit/i }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(801, {
        recipe: expect.objectContaining({
          lut_id: 'warm_portra',
          lut_strength: 0.75,
          masks: [
            expect.objectContaining({
              mask_type: 'subject',
              mask_url: '/media/mask/801/subject',
              exposure_ev: 0.8,
              invert: false,
            }),
          ],
        }),
      });
    });
  });

  it('T1.3: PhotoBookView Print Lab Preset selector (Blurb, Saal Digital) passes vendor_profile to POST /api/books/{id}/export and shows preflight_notes', async () => {
    vi.spyOn(apiClient, 'getBooks').mockResolvedValue({ items: [SAMPLE_BOOK] });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getBook').mockResolvedValue(SAMPLE_BOOK);

    const exportSpy = vi
      .spyOn(apiClient, 'exportBook')
      .mockResolvedValueOnce({
        book_id: 12,
        format: 'pdf',
        output_path: '/var/lib/mirrormere/exports/pacific_blurb.pdf',
        download_filename: 'pacific_blurb.pdf',
        page_count: 2,
        byte_size: 620_000,
        dpi_warning_count: 0,
        vendor_profile: 'blurb',
        preflight_notes: [
          'Formatted with 3.175mm Blurb PDF-to-Book trim & bleed margins.',
          'All placed photos meet 300 DPI print target.',
        ],
      })
      .mockResolvedValueOnce({
        book_id: 12,
        format: 'pdf',
        output_path: '/var/lib/mirrormere/exports/pacific_saal.pdf',
        download_filename: 'pacific_saal.pdf',
        page_count: 2,
        byte_size: 640_000,
        dpi_warning_count: 0,
        vendor_profile: 'saal_digital',
        preflight_notes: ['Color profile tagged sRGB IEC61966-2.1 for Saal Digital layflat print.'],
      });

    render(<PhotoBookView onOpenCloudApproval={vi.fn()} />);

    // Open the existing book
    fireEvent.click(await screen.findByText('Pacific Coast 2025'));
    const presetSelect = await screen.findByLabelText('Print Lab Preset');

    // Select Blurb and export
    fireEvent.change(presetSelect, { target: { value: 'blurb' } });
    fireEvent.click(screen.getByRole('button', { name: /Export Print-Ready PDF/i }));

    await waitFor(() => {
      expect(exportSpy).toHaveBeenNthCalledWith(1, 12, {
        format: 'pdf',
        vendor_profile: 'blurb',
      });
    });

    const notes1 = await screen.findByTestId('book-preflight-notes');
    expect(notes1).toHaveTextContent('Formatted with 3.175mm Blurb PDF-to-Book trim & bleed margins.');
    expect(screen.getByTestId('book-export-vendor-badge')).toHaveTextContent(
      'Blurb — PDF to Book',
    );

    // Switch to Saal Digital and export
    fireEvent.change(presetSelect, { target: { value: 'saal_digital' } });
    fireEvent.click(screen.getByRole('button', { name: /Export Print-Ready PDF/i }));

    await waitFor(() => {
      expect(exportSpy).toHaveBeenNthCalledWith(2, 12, {
        format: 'pdf',
        vendor_profile: 'saal_digital',
      });
    });

    const notes2 = await screen.findByTestId('book-preflight-notes');
    expect(notes2).toHaveTextContent(
      'Color profile tagged sRGB IEC61966-2.1 for Saal Digital layflat print.',
    );
  });

  it('T2.2: TimelineView video hover-scrubs sprite frames & LoupeView auto-seeks matched_timestamp_sec, seeks on transcript click, and calls POST /api/assets/{id}/video/transcribe', async () => {
    // 1. TimelineView video hover-scrub sprite frames
    const { unmount } = render(
      <TimelineView
        assets={[SAMPLE_VIDEO]}
        totalCount={1}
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
        libraries={[{ id: 1, name: 'Main', root_path: '/photos' }]}
        offlineMode={false}
        pipelineStatus={null}
        searchInputRef={{ current: null }}
        onOpenSettings={vi.fn()}
        onOpenPipeline={vi.fn()}
        onOpenHelp={vi.fn()}
      />,
    );

    const videoTile = await screen.findByTestId('asset-tile-802');
    expect(screen.getByTestId('video-matched-ts-802')).toHaveTextContent('Match 00:42');

    vi.spyOn(videoTile, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 200,
      height: 200,
      right: 200,
      bottom: 200,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    // Hover halfway across the tile -> frame 6 of 12, timestamp 01:00
    fireEvent.mouseMove(videoTile, { clientX: 100 });
    const scrubOverlay = await screen.findByTestId('video-sprite-scrub-802');
    expect(scrubOverlay).toHaveAttribute('data-frame-index', '6');
    expect(screen.getByTestId('video-scrub-time-802')).toHaveTextContent('01:00');
    unmount();

    // 2. LoupeView auto-seek, clickable transcript seek, and Transcribe Audio (Local)
    const transcribeSpy = vi.spyOn(apiClient, 'transcribeVideo').mockResolvedValue({
      segments_count: 1,
      transcript_segments: [
        {
          id: 201,
          asset_id: 802,
          start_sec: 75,
          end_sec: 79,
          text: 'Make a wish!',
          language: 'en',
        },
      ],
    });

    render(
      <LoupeView
        summary={SAMPLE_VIDEO}
        detail={SAMPLE_VIDEO_DETAIL}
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
      />,
    );

    const videoEl = screen.getByTestId('loupe-video-player') as HTMLVideoElement;
    // Auto-seeked to matched_timestamp_sec = 42 on open
    await waitFor(() => {
      expect(videoEl.currentTime).toBe(42);
    });

    // Click earlier transcript segment (00:12) -> seeks video.currentTime to 12
    const seg101 = screen.getByTestId('transcript-segment-101');
    expect(seg101).toHaveTextContent('00:12');
    expect(seg101).toHaveTextContent('Gather around everyone!');
    fireEvent.click(seg101);
    expect(videoEl.currentTime).toBe(12);

    // Click "happy birthday!" segment (00:42) -> seeks video.currentTime to 42
    fireEvent.click(screen.getByTestId('transcript-segment-102'));
    expect(videoEl.currentTime).toBe(42);

    // Click "Transcribe Audio (Local)" -> calls POST /api/assets/802/video/transcribe
    const panel = screen.getByTestId('loupe-video-intelligence');
    fireEvent.click(within(panel).getByRole('button', { name: /Transcribe Audio \(Local\)/i }));
    await waitFor(() => {
      expect(transcribeSpy).toHaveBeenCalledWith(802);
    });

    const newSeg = await screen.findByTestId('transcript-segment-201');
    expect(newSeg).toHaveTextContent('01:15');
    expect(newSeg).toHaveTextContent('Make a wish!');
    fireEvent.click(newSeg);
    expect(videoEl.currentTime).toBe(75);
  });

  it('Plain-English Sprint 2B labels & Settings opt-in Automatic Video Speech Transcription toggle', async () => {
    expect(formatLaneLabel('audio_cpu')).toBe('Video Speech Transcription');
    expect(formatJobType('video_keyframes')).toBe('Video Scene Indexing');
    expect(formatJobType('video_transcribe')).toBe('Speech Transcription');
    expect(formatJobType('cloud_ask')).toBe('Ask Mirrormere (Cloud AI)');
    expect(formatCloudOperation('cloud_ask')).toBe('Ask Mirrormere (Cloud AI)');

    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 12,
      settings: {
        audio_transcription_enabled: 'false',
        ocr_enabled: 'true',
      },
      secrets: { gemini_api_key: { configured: false, hint: null } },
      hardware_profile: {
        cpu_cores: 16,
        ram_gib: 32,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 500,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/geonames.sqlite',
      place_count: 150000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 10,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockResolvedValue({
      settings_version: 13,
      settings: { audio_transcription_enabled: 'true' },
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={3}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    const toggle = (await screen.findByLabelText(
      'Automatic Video Speech Transcription',
    )) as HTMLInputElement;
    expect(toggle.checked).toBe(false);

    fireEvent.click(toggle);
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ audio_transcription_enabled: 'true' });
    });
  });
});
