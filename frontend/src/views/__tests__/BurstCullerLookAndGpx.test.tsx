import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { studioApi } from '../../api/studio';
import {
  type AssetDetail,
  type AssetSummary,
  type CloudBurstScoreResult,
  type CollectionOut,
  DEFAULT_PARAMETRIC_RECIPE,
  type LutInfoOut,
  type ParametricRecipe,
  type TripRoutePoint,
} from '../../api/types';
import { BestShotReviewModal } from '../../components/BestShotReviewModal';
import {
  applyFocusPeakingToImageData,
  CompareSelectedModal,
  extractEyeFocusCenter,
} from '../../components/CompareSelectedModal';
import { TripRouteMap } from '../../components/TripRouteMap';
import { DevelopPanel } from '../../darkroom/DevelopPanel';
import { TripsView } from '../TripsView';

function makeAsset(
  overrides: Partial<AssetSummary> & { id: number; filename: string },
): AssetSummary {
  return {
    library_id: 1,
    rel_path: overrides.filename,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2026-11-02T10:10:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Kyoto, Japan',
    scene_summary: 'Autumn temple portrait',
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${overrides.id}/micro_320`,
    grid_url: `/media/proxy/${overrides.id}/grid_640`,
    sharpness_score: 0.85,
    ...overrides,
  };
}

function makeDetail(asset: AssetSummary, overrides: Partial<AssetDetail> = {}): AssetDetail {
  return {
    ...asset,
    loupe_url: `/media/proxy/${asset.id}/loupe_2560`,
    original_url: `/media/original/${asset.id}`,
    live_video_url: null,
    byte_size: 8_400_000,
    metadata: null,
    location: null,
    vlm: null,
    pairs: [],
    user_caption: null,
    faces: [],
    ...overrides,
  };
}

describe('P3: Eye-Locked Focus-Peaking Culler, Reference OKLab Look Transfer & GPX Story Trips', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('extractEyeFocusCenter computes face eye-line anchor and falls back to (0.5, 0.42); focus peaking detects crisp edges', () => {
    expect(extractEyeFocusCenter([])).toEqual({ x: 0.5, y: 0.42, source: 'fallback' });

    const faceAnchor = extractEyeFocusCenter([
      { bbox_x: 0.1, bbox_y: 0.1, bbox_w: 0.05, bbox_h: 0.05, det_score: 0.7 },
      { bbox_x: 0.2, bbox_y: 0.2, bbox_w: 0.4, bbox_h: 0.5, det_score: 0.98 },
    ]);
    expect(faceAnchor.source).toBe('face');
    expect(faceAnchor.x).toBeCloseTo(0.4, 2);
    expect(faceAnchor.y).toBeCloseTo(0.39, 2);

    // Flat image produces zero sharp focus-peaking pixels
    const flat = new Uint8ClampedArray(16 * 16 * 4).fill(128);
    expect(applyFocusPeakingToImageData(flat, 16, 16).sharpPixelCount).toBe(0);

    // Sharp black/white vertical edge produces non-zero cyan/red peaking pixels
    const edge = new Uint8ClampedArray(16 * 16 * 4);
    for (let y = 0; y < 16; y += 1) {
      for (let x = 0; x < 16; x += 1) {
        const v = x >= 8 ? 255 : 0;
        const off = (y * 16 + x) * 4;
        edge[off] = v;
        edge[off + 1] = v;
        edge[off + 2] = v;
        edge[off + 3] = 255;
      }
    }
    const peaked = applyFocusPeakingToImageData(edge, 16, 16);
    expect(peaked.sharpPixelCount).toBeGreaterThan(0);
    expect(peaked.peakScore).toBeGreaterThan(0);
  });

  it('CompareSelectedModal supports Z Eye-Lock 1:1 with per-photo face anchors, lockstep pan, F focus peaking, and P/X/1-5 auto-advance', async () => {
    const a1 = makeAsset({ id: 901, filename: 'BURST_01.ARW', sharpness_score: 0.8 });
    const a2 = makeAsset({ id: 902, filename: 'BURST_02.ARW', sharpness_score: 0.95 });
    const a3 = makeAsset({ id: 903, filename: 'BURST_03.ARW', sharpness_score: 0.7 });

    const getAssetSpy = vi.spyOn(apiClient, 'getAsset').mockImplementation(async (id) => {
      if (id === 901) {
        return makeDetail(a1, {
          original_url: '/media/original/901.jpg',
          faces: [
            {
              id: 1,
              asset_id: 901,
              bbox_x: 0.2,
              bbox_y: 0.1,
              bbox_w: 0.2,
              bbox_h: 0.25,
              det_score: 0.99,
              quality_score: 0.9,
              cluster_eligible: true,
              assignment_state: 'unassigned',
              person_id: null,
              person_name: null,
              suggested_person_id: null,
              suggested_person_name: null,
              suggestion_confidence: null,
              cluster_id: null,
              crop_url: null,
              is_exemplar: false,
            },
          ],
        });
      }
      return makeDetail(id === 902 ? a2 : a3, { faces: [] });
    });

    const patchSpy = vi
      .spyOn(apiClient, 'patchAsset')
      .mockImplementation(async (id, patch) =>
        makeDetail(a1, { id, flag: patch.flag ?? 'none', rating: patch.rating ?? 0 }),
      );

    render(
      <CompareSelectedModal
        isOpen={true}
        assets={[a1, a2, a3]}
        mode="library"
        onClose={vi.fn()}
      />,
    );

    const grid = screen.getByTestId('compare-grid');
    expect(grid).toHaveAttribute('data-eye-lock', 'false');
    expect(screen.getByTestId('compare-card-901')).toHaveAttribute('data-active-cull', 'true');

    // Press Z -> activates Eye-Lock 1:1, fetches face bboxes, zooms to original_url
    fireEvent.keyDown(window, { key: 'z' });

    await waitFor(() => {
      expect(getAssetSpy).toHaveBeenCalledWith(901);
      expect(grid).toHaveAttribute('data-eye-lock', 'true');
      expect(screen.getByTestId('compare-viewport-901')).toHaveAttribute(
        'data-eye-center',
        '0.30,0.20',
      );
      // Photo without faces falls back to portrait eye-line (0.50, 0.42)
      expect(screen.getByTestId('compare-viewport-902')).toHaveAttribute(
        'data-eye-center',
        '0.50,0.42',
      );
    });
    expect(screen.getByTestId('compare-img-901')).toHaveAttribute(
      'src',
      '/media/original/901.jpg',
    );
    // Original URL failure falls back gracefully to loupe_2560
    fireEvent.error(screen.getByTestId('compare-img-901'));
    expect(screen.getByTestId('compare-img-901')).toHaveAttribute(
      'src',
      '/media/proxy/901/loupe_2560',
    );

    // Dragging/panning one frame pans ALL frames in lockstep
    const vp1 = screen.getByTestId('compare-viewport-901');
    vi.spyOn(vp1, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 300,
      height: 200,
      right: 300,
      bottom: 200,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    fireEvent.pointerDown(vp1, { clientX: 150, clientY: 100 });
    fireEvent.pointerMove(vp1, { clientX: 60, clientY: 40 });
    fireEvent.pointerUp(vp1);

    // dx = -90 / (300 * 3) = -0.10 -> eyePanDelta.x = +0.10; dy = -60 / (200 * 3) = -0.10 -> eyePanDelta.y = +0.10
    expect(screen.getByTestId('compare-viewport-901')).toHaveAttribute(
      'data-eye-center',
      '0.40,0.30',
    );
    expect(screen.getByTestId('compare-viewport-902')).toHaveAttribute(
      'data-eye-center',
      '0.60,0.52',
    );

    // Press F -> toggles Focus Peaking canvas overlay across all frames
    fireEvent.keyDown(window, { key: 'f' });
    expect(grid).toHaveAttribute('data-focus-peaking', 'true');
    expect(screen.getByTestId('compare-focus-peaking-canvas-901')).toHaveAttribute(
      'data-peaking-active',
      'true',
    );
    expect(screen.getByTestId('compare-focus-peaking-canvas-902')).toBeInTheDocument();

    // Auto-Advance culling: press P on 901 -> commits pick & advances to 902
    fireEvent.keyDown(window, { key: 'p' });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(901, { flag: 'pick' });
      expect(screen.getByTestId('compare-card-902')).toHaveAttribute('data-active-cull', 'true');
    });

    // Press 5 on 902 -> commits 5-star rating & advances to 903
    fireEvent.keyDown(window, { key: '5' });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(902, { rating: 5 });
      expect(screen.getByTestId('compare-card-903')).toHaveAttribute('data-active-cull', 'true');
    });

    // Press X on 903 -> commits reject
    fireEvent.keyDown(window, { key: 'x' });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(903, { flag: 'reject' });
    });

    // Toggle Auto-Advance OFF: rating card 901 keeps focus on 901
    fireEvent.click(screen.getByTestId('compare-card-901'));
    expect(screen.getByTestId('compare-card-901')).toHaveAttribute('data-active-cull', 'true');
    fireEvent.click(screen.getByTestId('compare-auto-advance-btn'));
    expect(screen.getByTestId('compare-auto-advance-btn')).toHaveAttribute('aria-pressed', 'false');
    fireEvent.keyDown(window, { key: '3' });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(901, { rating: 3 });
    });
    expect(screen.getByTestId('compare-card-901')).toHaveAttribute('data-active-cull', 'true');
  });

  it('BestShotReviewModal supports Z Eye-Lock 1:1, F Focus Peaking, and Auto-Advance culling hotkeys', async () => {
    const s1 = makeAsset({ id: 801, filename: 'SHOT_1.jpg' });
    const s2 = makeAsset({ id: 802, filename: 'SHOT_2.jpg' });
    const initialResult: CloudBurstScoreResult = {
      best_asset_id: 801,
      rationale: 'Sharp eyes on SHOT_1.',
      ranking: [
        { asset_id: 801, score: 9.4, notes: 'Crisp' },
        { asset_id: 802, score: 7.5, notes: 'Soft' },
      ],
      asset_ids: [801, 802],
      model_id: 'gpt-4.1',
      provider: 'openai_compat',
      burst_group_id: null,
    };

    vi.spyOn(apiClient, 'getAsset').mockImplementation(async (id) =>
      makeDetail(id === 801 ? s1 : s2, { faces: [] }),
    );
    const patchSpy = vi
      .spyOn(apiClient, 'patchAsset')
      .mockImplementation(async (id, patch) =>
        makeDetail(s1, { id, flag: patch.flag ?? 'none', rating: patch.rating ?? 0 }),
      );

    render(
      <BestShotReviewModal
        open={true}
        assets={[s1, s2]}
        initialResult={initialResult}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByTestId('best-shot-inspected-filename')).toHaveTextContent('SHOT_1.jpg');

    // Toggle Eye-Lock 1:1 via hotkey Z
    fireEvent.keyDown(window, { key: 'z' });
    expect(screen.getByTestId('best-shot-review-modal')).toHaveAttribute('data-eye-lock', 'true');
    expect(screen.getByTestId('best-shot-main-preview')).toHaveAttribute('data-eye-lock', 'true');

    // Toggle Focus Peaking via hotkey F
    fireEvent.keyDown(window, { key: 'f' });
    expect(screen.getByTestId('best-shot-review-modal')).toHaveAttribute(
      'data-focus-peaking',
      'true',
    );
    expect(screen.getByTestId('best-shot-main-focus-peaking-canvas-801')).toBeInTheDocument();

    // Press 4 -> rates SHOT_1 4 stars and auto-advances to SHOT_2
    fireEvent.keyDown(window, { key: '4' });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(801, { rating: 4 });
      expect(screen.getByTestId('best-shot-inspected-filename')).toHaveTextContent('SHOT_2.jpg');
    });
  });

  it('DevelopPanel opens ReferenceLookModal, searches/picks reference photo, calls matchReferenceLut, and applies matched LUT live', async () => {
    const sourcePhoto = makeAsset({ id: 500, filename: 'RAW_CURRENT.ARW' });
    const favRef = makeAsset({ id: 501, filename: 'GOLDEN_KYOTO.JPG', rating: 5 });
    const searchRef = makeAsset({ id: 502, filename: 'CINEMA_RAIN.JPG', rating: 4 });
    const matchedLut: LutInfoOut = {
      id: 'ref_cinema_rain',
      name: 'Cinema Rain Grade',
      description: 'OKLab reference look',
      category: 'reference_match',
      is_builtin: false,
      preview_swatches: ['#1d2b3a', '#4a7c89', '#e5b884'],
    };

    vi.spyOn(studioApi, 'getAiDenoiseStatus').mockResolvedValue({
      asset_id: 500,
      status: 'none',
      model_id: null,
      amount: 0,
      provider: null,
      width: null,
      height: null,
      gain_scale: null,
      elapsed_ms: null,
      job_id: null,
      created_at: null,
    });
    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue([]);
    vi.spyOn(studioApi, 'listVirtualCopies').mockResolvedValue([]);

    const getAssetsSpy = vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [sourcePhoto, favRef],
      next_cursor: null,
      total_count: 2,
    });
    const searchSpy = vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [searchRef],
      total_count: 1,
      mode: 'hybrid',
      query_ms: 12,
      next_cursor: null,
    });
    const getLutsSpy = vi.spyOn(apiClient, 'getLuts').mockResolvedValue({
      items: [matchedLut],
    });
    const matchSpy = vi.spyOn(studioApi, 'matchReferenceLut').mockResolvedValue(matchedLut);

    function Harness() {
      const [recipe, setRecipe] = useState<ParametricRecipe>(DEFAULT_PARAMETRIC_RECIPE);
      return (
        <div>
          <div data-testid="harness-lut-id">{recipe.lut_id ?? 'none'}</div>
          <div data-testid="harness-lut-strength">{recipe.lut_strength ?? 0}</div>
          <DevelopPanel
            summary={sourcePhoto}
            assetAspectRatio={1.5}
            displayImageUrl="/media/proxy/500/loupe_2560"
            sampledPixels={null}
            recipeDraft={recipe}
            activeStack={null}
            autoSaveState="saved"
            canUndo={false}
            canRedo={false}
            savingEdit={false}
            editNotice={null}
            editError={null}
            showClipping={false}
            cropModeActive={false}
            pointSelectActive={false}
            pointSelectPoints={[]}
            pointSelectBusy={false}
            spotHealTool={{
              active: false,
              mode: 'heal',
              radius: 0.03,
              feather: 0.5,
              opacity: 1,
              cloneSource: null,
            }}
            luts={[]}
            uploadingLut={false}
            lutError={null}
            recommendedLutIds={[]}
            generatingMaskType={null}
            maskError={null}
            overlayMaskType={null}
            tasteProfile={null}
            lockedSliders={[]}
            applyingStyle={false}
            tasteExplanation={null}
            tasteConfidence={null}
            autoDeveloping={false}
            autoDevelopReason={null}
            tasteError={null}
            cloudProvider="gemini"
            activeProposeJob={null}
            activeCleanupJob={null}
            selectedLookChip={null}
            guidedLookPrompt=""
            effectiveGuidedPrompt={undefined}
            cleanupPrompt=""
            proposals={[]}
            variants={[]}
            activeVariant={null}
            activeCompareMode="original"
            onUpdateRecipe={(updater) => setRecipe((prev) => updater(prev))}
            onUndo={vi.fn()}
            onRedo={vi.fn()}
            onSaveEdit={vi.fn()}
            onRevertEdit={vi.fn()}
            onOpenSaveVersion={vi.fn()}
            onOpenXmpExport={vi.fn()}
            onToggleClipping={vi.fn()}
            onToggleCropMode={vi.fn()}
            onSharpenMaskPreviewChange={vi.fn()}
            onTogglePointSelect={vi.fn()}
            onClearPointSelect={vi.fn()}
            onUpdateSpotHealTool={vi.fn()}
            onUploadLutFile={vi.fn()}
            onGenerateMask={vi.fn()}
            onToggleOverlayMask={vi.fn()}
            onToggleSliderLock={vi.fn()}
            onApplyMyStyle={vi.fn()}
            onAutoDevelopLocal={vi.fn()}
            onSelectLookChip={vi.fn()}
            onGuidedLookPromptChange={vi.fn()}
            onCleanupPromptChange={vi.fn()}
            onRecordApprovedCloudJob={vi.fn()}
            onProposalAction={vi.fn()}
            onSelectVariantMode={vi.fn()}
          />
        </div>
      );
    }

    render(<Harness />);

    // Open Match Reference Photo modal from Film Looks section
    fireEvent.click(screen.getByTestId('match-reference-photo-btn'));
    const modal = await screen.findByTestId('reference-look-modal');
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenCalledWith({ min_rating: 4, limit: 48 });
      expect(within(modal).getByTestId('reference-look-item-501')).toBeInTheDocument();
    });

    // Search library for another reference photo
    fireEvent.change(within(modal).getByTestId('reference-look-search-input'), {
      target: { value: 'cinema rain' },
    });
    fireEvent.click(within(modal).getByTestId('reference-look-search-btn'));
    await waitFor(() => {
      expect(searchSpy).toHaveBeenCalledWith({ q: 'cinema rain', limit: 48 });
      expect(within(modal).getByTestId('reference-look-item-502')).toBeInTheDocument();
    });

    // Select reference photo, set custom look name & strength = 70%, click Extract & Match Look
    fireEvent.click(within(modal).getByTestId('reference-look-item-502'));
    fireEvent.change(within(modal).getByTestId('reference-look-name-input'), {
      target: { value: 'Cinema Rain Grade' },
    });
    fireEvent.change(within(modal).getByTestId('reference-look-strength-slider'), {
      target: { value: '70' },
    });
    fireEvent.click(within(modal).getByTestId('reference-look-extract-btn'));

    await waitFor(() => {
      expect(matchSpy).toHaveBeenCalledWith({
        source_asset_id: 500,
        reference_asset_id: 502,
        name: 'Cinema Rain Grade',
        strength: 0.7,
        apply_to_source: false,
      });
      expect(screen.queryByTestId('reference-look-modal')).not.toBeInTheDocument();
      expect(screen.getByTestId('harness-lut-id')).toHaveTextContent('ref_cinema_rain');
      expect(screen.getByTestId('harness-lut-strength')).toHaveTextContent('0.7');
      expect(screen.getByTestId('lut-card-ref_cinema_rain')).toBeInTheDocument();
    });
    expect(getLutsSpy).toHaveBeenCalled();
  });

  it('TripsView supports GPX Track import, Bridge Mirrorless GPS from Phone, and 1-click Publish as Editorial Share Gallery', async () => {
    const trip: CollectionOut = {
      id: 77,
      name: 'Tokyo → Kyoto — Nov 2026',
      description: 'Autumn rail journey',
      kind: 'trip',
      asset_count: 14,
      cover_urls: ['/media/proxy/1/micro_320'],
      trip_start_utc: '2026-11-01T09:00:00Z',
      trip_end_utc: '2026-11-05T18:00:00Z',
      trip_location_label: 'Tokyo → Kyoto',
      updated_at: '2026-11-06T00:00:00Z',
    };

    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [trip] });

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const body = init?.body ? JSON.parse(String(init.body)) : {};

      if (url.endsWith('/api/geo/import-gpx')) {
        return new Response(
          JSON.stringify({
            track_point_count: 12,
            track_start_utc: '2026-11-02T10:00:00Z',
            track_end_utc: '2026-11-02T11:00:00Z',
            matched_count: 1,
            applied_count: body.apply ? 1 : 0,
            applied: Boolean(body.apply),
            source: 'gpx_bridge',
            matches: [
              {
                asset_id: 201,
                filename: 'DSC0201.ARW',
                captured_at: '2026-11-02T10:15:00Z',
                matched_lat: 35.0116,
                matched_lon: 135.7681,
                gap_seconds: 12,
                source: 'gpx_bridge',
                place_name: 'Kyoto',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      if (url.endsWith('/api/geo/bridge-camera-gps')) {
        return new Response(
          JSON.stringify({
            reference_point_count: 8,
            matched_count: 1,
            applied_count: body.apply ? 1 : 0,
            applied: Boolean(body.apply),
            source: 'phone_bridge',
            matches: [
              {
                asset_id: 202,
                filename: 'DSCF202.RAF',
                captured_at: '2026-11-02T10:22:00Z',
                camera_model: 'X-T5',
                matched_lat: 35.012,
                matched_lon: 135.769,
                gap_seconds: 45,
                reference_asset_id: 99,
                source: 'phone_bridge',
                place_name: 'Kyoto',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      if (url.endsWith('/api/trips/77/publish-share')) {
        return new Response(
          JSON.stringify({
            share_link_id: 33,
            slug: 'tokyo-kyoto-abc123',
            url: 'https://mirrormere.app/s/tokyo-kyoto-abc123',
            asset_count: 14,
            title: 'Tokyo → Kyoto',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      return new Response(JSON.stringify({ items: [trip] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: writeTextMock },
      configurable: true,
    });

    render(<TripsView onOpenLoupeWithAssets={vi.fn()} />);
    await screen.findByTestId('trip-card-77');

    // 1. Import GPX Track workflow: upload .gpx -> offset slider -> preview -> apply
    fireEvent.click(screen.getByTestId('trips-import-gpx-btn'));
    const gpxModal = screen.getByTestId('gpx-import-modal');
    const gpxContent =
      '<gpx version="1.1"><trk><trkseg><trkpt lat="35.0116" lon="135.7681"><time>2026-11-02T10:15:00Z</time></trkpt></trkseg></trk></gpx>';
    const file = new File([gpxContent], 'kyoto.gpx', { type: 'application/gpx+xml' });
    fireEvent.change(within(gpxModal).getByTestId('gpx-file-input'), {
      target: { files: [file] },
    });

    await waitFor(() => {
      expect(within(gpxModal).getByTestId('gpx-xml-textarea')).toHaveValue(gpxContent);
    });
    fireEvent.change(within(gpxModal).getByTestId('gpx-clock-offset-slider'), {
      target: { value: '300' },
    });
    expect(within(gpxModal).getByTestId('gpx-clock-offset-label')).toHaveTextContent('+5 min');

    fireEvent.click(within(gpxModal).getByTestId('gpx-preview-btn'));
    expect(await within(gpxModal).findByTestId('gpx-match-row-201')).toHaveTextContent(
      'DSC0201.ARW',
    );
    fireEvent.click(within(gpxModal).getByTestId('gpx-apply-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('trips-notice')).toHaveTextContent(/geotagged 1 photo/i);
    });
    fireEvent.click(within(gpxModal).getByLabelText('Close Import GPX Track'));

    // 2. Bridge Mirrorless GPS from Phone workflow: auto-preview -> 1-click Apply
    fireEvent.click(screen.getByTestId('trips-bridge-phone-gps-btn'));
    const bridgeModal = screen.getByTestId('phone-gps-bridge-modal');
    expect(await within(bridgeModal).findByTestId('phone-bridge-match-202')).toHaveTextContent(
      'DSCF202.RAF',
    );
    fireEvent.click(within(bridgeModal).getByTestId('phone-bridge-apply-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('trips-notice')).toHaveTextContent(/Bridged GPS from phone to 1/i);
    });
    fireEvent.click(within(bridgeModal).getByLabelText('Close Bridge Mirrorless GPS'));

    // 3. 1-click Publish as Editorial Share Gallery on trip card -> shows live URL + Copy button
    fireEvent.click(screen.getByTestId('trip-publish-share-btn-77'));
    const shareLinkBanner = await screen.findByTestId('trip-share-link-77');
    expect(shareLinkBanner).toHaveTextContent('https://mirrormere.app/s/tokyo-kyoto-abc123');
    fireEvent.click(screen.getByTestId('trip-copy-share-btn-77'));
    expect(writeTextMock).toHaveBeenCalledWith('https://mirrormere.app/s/tokyo-kyoto-abc123');
    expect(fetchMock).toHaveBeenCalled();
  });

  it('TripRouteMap interpolates non-GPS mirrorless photos and animates multi-stop route playback', () => {
    vi.useFakeTimers();
    const points: TripRoutePoint[] = [
      {
        asset_id: 1,
        lat: 35.6762,
        lon: 139.6503,
        captured_at: '2026-11-01T09:00:00Z',
        place_label: 'Tokyo',
        micro_url: '/media/proxy/1/micro_320',
      },
      {
        asset_id: 3,
        lat: 35.0116,
        lon: 135.7681,
        captured_at: '2026-11-01T13:00:00Z',
        place_label: 'Kyoto',
        micro_url: '/media/proxy/3/micro_320',
      },
    ];
    const tripAssets: AssetSummary[] = [
      makeAsset({ id: 1, filename: 'PHONE_TOKYO.JPG', captured_at: '2026-11-01T09:00:00Z' }),
      makeAsset({
        id: 2,
        filename: 'SONY_SHINKANSEN.ARW',
        captured_at: '2026-11-01T11:00:00Z',
        location_short: null,
      }),
      makeAsset({ id: 3, filename: 'PHONE_KYOTO.JPG', captured_at: '2026-11-01T13:00:00Z' }),
    ];

    const onSelectAsset = vi.fn();
    render(
      <TripRouteMap
        points={points}
        tripAssets={tripAssets}
        onSelectAsset={onSelectAsset}
      />,
    );

    // Non-GPS mirrorless shot #2 is interpolated cleanly between Tokyo and Kyoto
    expect(screen.getByTestId('trip-route-interpolated-badge')).toHaveTextContent(
      '+1 mirrorless interpolated',
    );
    expect(screen.getByTestId('trip-route-stop-2')).toHaveAttribute('data-interpolated', 'true');
    expect(screen.getByTestId('trip-route-stop-counter')).toHaveTextContent('Stop 1 / 3');

    // Play route playback steps automatically through Stop 1 -> Stop 2 (interpolated) -> Stop 3
    fireEvent.click(screen.getByTestId('trip-route-play-btn'));
    act(() => {
      vi.advanceTimersByTime(1350);
    });
    expect(screen.getByTestId('trip-route-stop-counter')).toHaveTextContent('Stop 2 / 3');
    expect(screen.getByTestId('trip-route-active-preview')).toHaveTextContent('Interpolated');

    // Scrubber jumps directly to Stop 3 (Kyoto)
    fireEvent.change(screen.getByTestId('trip-route-scrubber'), { target: { value: '2' } });
    expect(screen.getByTestId('trip-route-stop-counter')).toHaveTextContent('Stop 3 / 3');
    expect(screen.getByTestId('trip-route-active-preview')).toHaveTextContent('Kyoto');
  });
});
