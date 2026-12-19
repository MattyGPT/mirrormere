import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import {
  type AssetDetail,
  type AssetSummary,
  type CollectionOut,
  DEFAULT_PARAMETRIC_RECIPE,
  type PeopleOverviewResponse,
} from '../../api/types';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
} from '../../components/CloudApprovalModal';
import {
  ARCHIVAL_RESTORE_INSTRUCTION,
  DarkroomBriefingPanel,
} from '../../components/DarkroomBriefingPanel';
import { StaticGalleryModal } from '../../components/StaticGalleryModal';
import { useVimRouter } from '../../keyboard/useVimRouter';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { CollectionsView } from '../CollectionsView';
import { LoupeView } from '../LoupeView';
import { PeopleView } from '../PeopleView';
import { SettingsView } from '../SettingsView';

const SAMPLE_ASSET: AssetSummary = {
  id: 901,
  library_id: 1,
  rel_path: '2016/Family/PORTRAIT_901.JPG',
  filename: 'PORTRAIT_901.JPG',
  media_type: 'photo',
  width: 1200,
  height: 800,
  aspect_ratio: 1.5,
  captured_at: '2016-06-14T15:30:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Seattle, Washington',
  scene_summary: 'Family portrait at golden hour',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/901.webp',
  grid_url: '/media/grid/901.webp',
};

const SAMPLE_KEEPER: AssetSummary = {
  ...SAMPLE_ASSET,
  id: 902,
  rel_path: '2026/Coast/BURST_BEST_902.JPG',
  filename: 'BURST_BEST_902.JPG',
  width: 6000,
  height: 4000,
  captured_at: '2026-11-20T17:10:00Z',
  location_short: 'Astoria, Oregon',
  scene_summary: 'Sharpest burst keeper by the water',
  micro_url: '/media/micro/902.webp',
  grid_url: '/media/grid/902.webp',
};

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_ASSET,
  loupe_url: '/media/loupe/901.webp',
  original_url: '/media/original/901.jpg',
  live_video_url: null,
  byte_size: 2_400_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  available_masks: [],
};

const SAMPLE_COLLECTION: CollectionOut = {
  id: 55,
  name: 'Kyoto Autumn',
  description: 'Highlights for family',
  kind: 'manual',
  asset_count: 14,
  cover_urls: ['/media/micro/901.webp'],
  updated_at: '2026-12-19T02:00:00Z',
};

function BriefingShortcutHarness({
  onLaunchRestore,
  onNavigateView,
}: {
  onLaunchRestore: (launch: CloudApprovalLaunch) => void;
  onNavigateView: (view: string) => void;
}) {
  const [briefingOpen, setBriefingOpen] = useState(false);

  useVimRouter({
    mode: briefingOpen ? 'settings' : 'grid',
    pipelineOpen: false,
    onToggleBriefing: () => setBriefingOpen((v) => !v),
    onEscape: () => setBriefingOpen(false),
  });

  return (
    <DarkroomBriefingPanel
      open={briefingOpen}
      onClose={() => setBriefingOpen(false)}
      onOpenLoupeWithAssets={vi.fn()}
      onOpenCloudApproval={onLaunchRestore}
      onNavigateView={(view) => onNavigateView(view)}
    />
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Sprint 2C Frontend Views & Interactions', () => {
  it('T3.1: CloudApprovalModal renders likeness_references checkboxes and sends selected reference_face_ids on approve', async () => {
    const estimateSpy = vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue({
      operation_type: 'cloud_cleanup_nano',
      model_id: 'gemini-nano-banana-3',
      asset_count: 1,
      asset_ids: [901],
      proxy_tier: 'cloud_edit_2560',
      max_proxy_long_edge: 2560,
      estimated_payload_mb: 0.42,
      estimated_input_tokens: 2100,
      estimated_output_tokens: 900,
      estimated_cost_usd: 0.0504,
      monthly_spent_usd: 1.0,
      monthly_budget_usd: 25.0,
      remaining_budget_usd: 24.0,
      would_exceed_budget: false,
      offline_mode: false,
      api_key_configured: true,
      exif_stripped: true,
      pricing_note: 'Nano Banana 3 (2K)',
      likeness_references: [
        {
          face_id: 301,
          person_id: 1,
          person_name: 'Elena',
          crop_url: '/media/face/301',
          captured_year: 2016,
          eye_sharpness: 0.94,
          reason: 'Sharpest same-era portrait',
        },
        {
          face_id: 302,
          person_id: 2,
          person_name: 'Jonas',
          crop_url: '/media/face/302',
          captured_year: 2017,
          eye_sharpness: 0.89,
          reason: 'Pinned reference face',
        },
      ],
    });

    const approveSpy = vi.spyOn(apiClient, 'approveCloud').mockResolvedValue({
      approval_id: 711,
      job_id: 811,
      status: 'queued',
      expires_at: '2026-12-19T03:30:00Z',
      estimated_cost_usd: 0.0504,
      model_id: 'gemini-nano-banana-3',
      proxy_tier: 'cloud_edit_2560',
      max_proxy_long_edge: 2560,
    });

    render(
      <CloudApprovalModal
        launch={{
          operationType: 'cloud_cleanup_nano',
          assets: [SAMPLE_ASSET],
          instruction: ARCHIVAL_RESTORE_INSTRUCTION,
          attachLikenessRefs: true,
        }}
        onClose={vi.fn()}
      />,
    );

    const refsSection = await screen.findByTestId('cloud-likeness-references');
    expect(refsSection).toHaveTextContent('Likeness References (Keep Faces Authentic)');
    expect(refsSection).toHaveTextContent('Elena');
    expect(refsSection).toHaveTextContent('2016');
    expect(refsSection).toHaveTextContent('Jonas');
    expect(refsSection).toHaveTextContent(
      /Selected local face crops help Nano Banana 3 preserve exact likeness — never stored or trained on/i,
    );
    expect(estimateSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        operation_type: 'cloud_cleanup_nano',
        attach_likeness_refs: true,
      }),
    );

    const ref301 = screen.getByTestId('likeness-ref-checkbox-301') as HTMLInputElement;
    const ref302 = screen.getByTestId('likeness-ref-checkbox-302') as HTMLInputElement;
    expect(ref301.checked).toBe(true);
    expect(ref302.checked).toBe(true);

    // Uncheck Jonas (face 302), leaving only Elena (face 301)
    fireEvent.click(ref302);
    expect(ref302.checked).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: /Approve & Send to Cloud/i }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_cleanup_nano',
          attach_likeness_refs: true,
          reference_face_ids: [301],
          user_confirmed: true,
        }),
      );
    });
  });

  it('T3.1: DarkroomBriefingPanel opens on "g h", renders archival rescue candidates, and triggers Nano Banana 3 restore approval', async () => {
    const briefingSpy = vi.spyOn(apiClient, 'getDarkroomBriefing').mockResolvedValue({
      recent_burst_keepers: [SAMPLE_KEEPER],
      archival_rescue_candidates: [SAMPLE_ASSET],
      on_this_day_count: 7,
      on_this_day_preview: [SAMPLE_KEEPER],
      pending_duplicate_groups: 3,
      unnamed_clusters: 4,
      total_assets: 12450,
    });

    const onLaunchRestore = vi.fn();
    const onNavigateView = vi.fn();

    render(
      <BriefingShortcutHarness
        onLaunchRestore={onLaunchRestore}
        onNavigateView={onNavigateView}
      />,
    );

    expect(screen.queryByTestId('darkroom-briefing-panel')).not.toBeInTheDocument();

    // Trigger `g h` keyboard chord
    fireEvent.keyDown(window, { key: 'g' });
    fireEvent.keyDown(window, { key: 'h' });

    const panel = await screen.findByTestId('darkroom-briefing-panel');
    expect(panel).toHaveTextContent('100% Local · Zero Cloud');
    expect(briefingSpy).toHaveBeenCalledTimes(1);

    expect(await screen.findByTestId('briefing-keeper-902')).toBeInTheDocument();
    const rescueCard = await screen.findByTestId('briefing-rescue-card-901');
    expect(rescueCard).toHaveTextContent('PORTRAIT_901.JPG');
    expect(rescueCard).toHaveTextContent('2016');

    // Click 1-click "Restore with Nano Banana 3"
    fireEvent.click(within(rescueCard).getByRole('button', { name: /Restore with Nano Banana 3/i }));

    expect(onLaunchRestore).toHaveBeenCalledWith(
      expect.objectContaining({
        operationType: 'cloud_cleanup_nano',
        assets: [SAMPLE_ASSET],
        instruction: ARCHIVAL_RESTORE_INSTRUCTION,
        attachLikenessRefs: true,
      }),
    );

    // Quick jump to On This Day
    fireEvent.click(screen.getByTestId('briefing-jump-on-this-day'));
    expect(onNavigateView).toHaveBeenCalledWith('on_this_day');
  });

  it('T3.2 & T3.4: LoupeView "Apply My Style" sends locked_sliders to POST /api/assets/{id}/taste/predict and supports touch swipe navigation', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 901,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
    });
    vi.spyOn(apiClient, 'getLuts').mockResolvedValue({ items: [] });
    const profileSpy = vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 18,
      ready: true,
      min_edits_recommended: 5,
      median_recipe: {
        ...DEFAULT_PARAMETRIC_RECIPE,
        contrast: 14,
        temp_shift: 8,
        vibrance: 12,
      },
      style_summary: 'Warm natural tones with crisp contrast and lifted shadows.',
      top_luts: [{ lut_id: 'warm_portra', count: 9 }],
    });

    const predictSpy = vi.spyOn(apiClient, 'predictTasteEdit').mockResolvedValue({
      asset_id: 901,
      recipe: {
        ...DEFAULT_PARAMETRIC_RECIPE,
        exposure_ev: 0.4,
        contrast: 16,
        shadows: 24,
        temp_shift: 10,
      },
      confidence: 0.88,
      reference_asset_ids: [101, 102, 103],
      explanation: 'Matched 3 similar golden-hour portraits from your saved edits (kept Exposure locked).',
    });

    const onPrev = vi.fn();
    const onNext = vi.fn();

    render(
      <LoupeView
        summary={SAMPLE_ASSET}
        detail={SAMPLE_DETAIL}
        loadingDetail={false}
        index={1}
        totalCount={5}
        hasPrev={true}
        hasNext={true}
        inspectorOpen={true}
        editModeOpen={true}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={onPrev}
        onNext={onNext}
        onToggleInspector={vi.fn()}
        onToggleEditMode={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    // Taste profile summary renders from GET /api/taste/profile
    expect(await screen.findByTestId('taste-profile-summary')).toHaveTextContent(
      'Warm natural tones with crisp contrast and lifted shadows.',
    );
    expect(profileSpy).toHaveBeenCalledTimes(1);

    // Adjust Exposure to 0.4 EV and lock Exposure slider
    const exposureSlider = screen.getByLabelText('Exposure') as HTMLInputElement;
    fireEvent.change(exposureSlider, { target: { value: '0.4' } });

    const lockExposureBtn = screen.getByTestId('lock-slider-exposure_ev');
    fireEvent.click(lockExposureBtn);
    expect(lockExposureBtn).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('locked-sliders-count')).toHaveTextContent('1 locked');

    // Click "Apply My Style"
    fireEvent.click(screen.getByTestId('apply-my-style-btn'));

    await waitFor(() => {
      expect(predictSpy).toHaveBeenCalledWith(
        901,
        expect.objectContaining({
          locked_sliders: ['exposure_ev'],
          current_recipe: expect.objectContaining({ exposure_ev: 0.4 }),
        }),
      );
    });

    expect(await screen.findByTestId('taste-explanation')).toHaveTextContent(
      'Matched 3 similar golden-hour portraits from your saved edits (kept Exposure locked).',
    );
    expect((screen.getByLabelText('Contrast') as HTMLInputElement).value).toBe('16');
    expect((screen.getByLabelText('Exposure') as HTMLInputElement).value).toBe('0.4');

    // Touch swipe Left -> onNext, Touch swipe Right -> onPrev
    const stage = screen.getByTestId('loupe-stage');
    fireEvent.touchStart(stage, { touches: [{ clientX: 280, clientY: 200 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 160, clientY: 205 }] });
    expect(onNext).toHaveBeenCalledTimes(1);

    fireEvent.touchStart(stage, { touches: [{ clientX: 120, clientY: 200 }] });
    fireEvent.touchEnd(stage, { changedTouches: [{ clientX: 250, clientY: 210 }] });
    expect(onPrev).toHaveBeenCalledTimes(1);
  });

  it('T3.3: PeopleView switches All / People / Pets tabs via GET /api/people?entity_type=... and names Pet clusters', async () => {
    const allResponse: PeopleOverviewResponse = {
      people: [
        {
          id: 1,
          name: 'Elena',
          face_count: 25,
          asset_count: 20,
          suggestion_count: 0,
          cover_face_id: 11,
          cover_crop_url: '/media/face/11',
          is_favorite: true,
          entity_type: 'person',
          created_at: '2026-12-18T12:00:00Z',
        },
        {
          id: 2,
          name: 'Mochi',
          face_count: 14,
          asset_count: 12,
          suggestion_count: 0,
          cover_face_id: 12,
          cover_crop_url: '/media/face/12',
          is_favorite: false,
          entity_type: 'pet',
          created_at: '2026-12-18T12:00:00Z',
        },
      ],
      clusters: [
        {
          id: 41,
          face_count: 5,
          sample_faces: [],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
          entity_type: 'pet',
        },
      ],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 44,
        assigned_faces: 39,
        suggested_faces: 0,
        unnamed_clusters: 1,
        named_people: 2,
      },
    };

    const petsOnlyResponse: PeopleOverviewResponse = {
      ...allResponse,
      people: [allResponse.people[1]!],
      stats: { ...allResponse.stats, named_people: 1 },
    };

    const peopleOnlyResponse: PeopleOverviewResponse = {
      ...allResponse,
      people: [allResponse.people[0]!],
      clusters: [],
      stats: { ...allResponse.stats, named_people: 1, unnamed_clusters: 0 },
    };

    const getPeopleSpy = vi
      .spyOn(apiClient, 'getPeople')
      .mockImplementation(async (entityType) => {
        if (entityType === 'pet') return petsOnlyResponse;
        if (entityType === 'person') return peopleOnlyResponse;
        return allResponse;
      });

    const nameClusterSpy = vi.spyOn(apiClient, 'nameCluster').mockResolvedValue({
      person: {
        id: 3,
        name: 'Biscuit',
        face_count: 5,
        asset_count: 5,
        suggestion_count: 0,
        cover_face_id: null,
        cover_crop_url: null,
        is_favorite: false,
        entity_type: 'pet',
        created_at: '2026-12-19T02:30:00Z',
      },
      batch_uuid: 'batch-pet-41',
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    expect(await screen.findByText('People & Pets')).toBeInTheDocument();
    expect(getPeopleSpy).toHaveBeenCalledWith('all');
    expect(await screen.findByTestId('pet-badge-person-2')).toHaveTextContent('Pet');
    expect(screen.getByTestId('pet-badge-cluster-41')).toHaveTextContent('Pet');

    // Switch to Pets tab
    fireEvent.click(screen.getByTestId('people-filter-pet'));
    await waitFor(() => {
      expect(getPeopleSpy).toHaveBeenCalledWith('pet');
    });
    expect(screen.queryByTestId('person-card-1')).not.toBeInTheDocument();
    expect(screen.getByTestId('person-card-2')).toHaveTextContent('Mochi');

    // Name unnamed pet cluster #41 as "Biscuit"
    const clusterInput = screen.getByLabelText('Name cluster 41');
    fireEvent.change(clusterInput, { target: { value: 'Biscuit' } });
    fireEvent.submit(clusterInput.closest('form')!);

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(41, {
        name: 'Biscuit',
        entity_type: 'pet',
      });
    });

    // Switch to People tab
    fireEvent.click(screen.getByTestId('people-filter-person'));
    await waitFor(() => {
      expect(getPeopleSpy).toHaveBeenCalledWith('person');
    });
    expect(await screen.findByTestId('person-card-1')).toHaveTextContent('Elena');
    expect(screen.queryByTestId('person-card-2')).not.toBeInTheDocument();
  });

  it('T3.4: StaticGalleryModal exports a password-protected static gallery via POST /api/collections/{id}/export-gallery and shows encrypted badge', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_COLLECTION] });
    vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [SAMPLE_ASSET],
      next_cursor: null,
      total_count: 1,
    });
    const exportGallerySpy = vi.spyOn(apiClient, 'exportStaticGallery').mockResolvedValue({
      collection_id: 55,
      output_dir: '/var/lib/mirrormere/exports/kyoto-autumn',
      index_html_path: '/var/lib/mirrormere/exports/kyoto-autumn/index.html',
      asset_count: 14,
      encrypted: true,
      total_bytes: 18_450_000,
    });

    render(<CollectionsView onOpenLoupeWithAssets={vi.fn()} />);

    // Open collection detail and click Export Web Gallery
    fireEvent.click(await screen.findByTestId('collection-card-55'));
    fireEvent.click(await screen.findByTestId('collection-export-gallery-btn'));

    const modal = await screen.findByTestId('static-gallery-modal');
    expect((within(modal).getByLabelText('Gallery Title') as HTMLInputElement).value).toBe(
      'Kyoto Autumn',
    );

    fireEvent.change(within(modal).getByLabelText('Gallery Password'), {
      target: { value: 'autumn-leaf-secret' },
    });
    fireEvent.change(within(modal).getByLabelText('Output Folder'), {
      target: { value: '/var/lib/mirrormere/exports/kyoto-autumn' },
    });
    fireEvent.click(within(modal).getByTestId('static-gallery-submit-btn'));

    await waitFor(() => {
      expect(exportGallerySpy).toHaveBeenCalledWith(55, {
        title: 'Kyoto Autumn',
        subtitle: 'Highlights for family',
        output_dir: '/var/lib/mirrormere/exports/kyoto-autumn',
        password: 'autumn-leaf-secret',
        max_long_edge: 2048,
        include_captions: true,
        include_dates: true,
      });
    });

    const success = await screen.findByTestId('static-gallery-success');
    expect(success).toHaveTextContent('/var/lib/mirrormere/exports/kyoto-autumn');
    expect(screen.getByTestId('static-gallery-encrypted-badge')).toHaveTextContent(
      'AES-GCM Encrypted',
    );
  });

  it('T3.3 & T3.4: SettingsView toggles Syncthing Drop-In Folder (is_inbox), Pet Recognition (Local), and Attach Likeness References by Default', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 20,
      settings: {
        pet_reid_enabled: 'true',
        likeness_refs_default: 'true',
        offline_mode: 'false',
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
      place_count: 100000,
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

    const updateLibSpy = vi.spyOn(apiClient, 'updateLibrary').mockResolvedValue({
      id: 7,
      name: 'Phone Sync',
      root_path: '/photos/phone-sync',
      is_inbox: true,
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 21,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[
            { id: 7, name: 'Phone Sync', root_path: '/photos/phone-sync', is_inbox: false },
          ]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    // Tab 1: Mobile / Syncthing Drop-In Folder checkbox
    const inboxCheckbox = (await screen.findByTestId(
      'library-inbox-checkbox-7',
    )) as HTMLInputElement;
    expect(inboxCheckbox.checked).toBe(false);
    fireEvent.click(inboxCheckbox);
    await waitFor(() => {
      expect(updateLibSpy).toHaveBeenCalledWith(7, { is_inbox: true });
    });

    // Tab 3: Attach Likeness References by Default
    fireEvent.click(screen.getByRole('tab', { name: /Cloud AI & Privacy/i }));
    const likenessToggle = (await screen.findByLabelText(
      'Attach Likeness References by Default',
    )) as HTMLInputElement;
    expect(likenessToggle.checked).toBe(true);
    fireEvent.click(likenessToggle);
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ likeness_refs_default: 'false' });
    });

    // Tab 4: Pet Recognition (Local)
    fireEvent.click(screen.getByRole('tab', { name: /Faces & Location/i }));
    const petToggle = (await screen.findByLabelText(
      'Pet Recognition (Local)',
    )) as HTMLInputElement;
    expect(petToggle.checked).toBe(true);
    fireEvent.click(petToggle);
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ pet_reid_enabled: 'false' });
    });
  });

  it('T3.4: StaticGalleryModal standalone renders without errors when closed', () => {
    const { container } = render(
      <StaticGalleryModal open={false} collection={SAMPLE_COLLECTION} onClose={vi.fn()} />,
    );
    expect(container.firstChild).toBeNull();
  });
});
