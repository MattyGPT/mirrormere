import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import {
  type AssetDetail,
  type AssetSummary,
  type CollectionOut,
  DEFAULT_PARAMETRIC_RECIPE,
} from '../../api/types';
import { SaveVersionModal } from '../../components/SaveVersionModal';
import { StaticGalleryModal } from '../../components/StaticGalleryModal';
import { XmpExportModal } from '../../components/XmpExportModal';
import { LoupeView } from '../LoupeView';

const ASSET_A: AssetSummary = {
  id: 101,
  library_id: 3,
  rel_path: '2024/Japan/DSC01024.JPG',
  filename: 'DSC01024.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2024-11-12T09:15:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Shibuya, Tokyo',
  scene_summary: 'Rainy neon crosswalk at dusk',
  blurhash_or_color: '#1e2433',
  micro_url: '/media/micro/101.webp',
  grid_url: '/media/grid/101.webp',
};

const ASSET_B: AssetSummary = {
  ...ASSET_A,
  id: 102,
  rel_path: '2024/Japan/DSC01025.JPG',
  filename: 'DSC01025.JPG',
  micro_url: '/media/micro/102.webp',
  grid_url: '/media/grid/102.webp',
};

const DETAIL_A: AssetDetail = {
  ...ASSET_A,
  loupe_url: '/media/loupe/101.webp',
  original_url: '/media/original/101.jpg',
  live_video_url: null,
  byte_size: 4_820_000,
  metadata: {
    camera_make: 'Sony',
    camera_model: 'ILCE-7M4',
    lens_model: 'FE 35mm F1.4 GM',
    focal_length_mm: 35,
    aperture: 1.4,
    shutter_speed: '1/250',
    iso: 800,
    gps_lat: 35.6595,
    gps_lon: 139.7004,
  },
  location: {
    country: 'Japan',
    region: 'Tokyo',
    city: 'Shibuya',
    locality: 'Shibuya Crossing',
    source: 'gps',
  },
  vlm: {
    model_id: 'qwen/qwen4-35b-a3b',
    scene_summary: 'Pedestrians crossing a rain-slicked intersection.',
    tags: ['street', 'neon'],
    subjects: ['pedestrians'],
    objects: ['umbrellas'],
    setting: 'urban street',
    lighting: 'neon dusk',
    mood: ['cinematic'],
    quality_sharpness: 'sharp',
    quality_exposure: 'balanced',
    quality_framing: 'strong',
    aesthetic_tier: 5,
    is_screenshot_or_doc: false,
    ocr_text: null,
  },
  pairs: [],
  user_caption: 'Initial note',
  faces: [
    {
      id: 9001,
      asset_id: 101,
      bbox_x: 0.2,
      bbox_y: 0.2,
      bbox_w: 0.15,
      bbox_h: 0.2,
      det_score: 0.99,
      quality_score: 0.9,
      cluster_eligible: true,
      person_id: 42,
      person_name: 'Alice',
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
      cluster_id: null,
      assignment_state: 'user_confirmed',
      crop_url: '/media/face/9001.webp',
      is_exemplar: false,
    },
    {
      id: 9002,
      asset_id: 101,
      bbox_x: 0.5,
      bbox_y: 0.25,
      bbox_w: 0.14,
      bbox_h: 0.18,
      det_score: 0.98,
      quality_score: 0.88,
      cluster_eligible: true,
      person_id: 42,
      person_name: 'Alice',
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
      cluster_id: null,
      assignment_state: 'user_confirmed',
      crop_url: '/media/face/9002.webp',
      is_exemplar: false,
    },
    {
      id: 9003,
      asset_id: 101,
      bbox_x: 0.7,
      bbox_y: 0.3,
      bbox_w: 0.12,
      bbox_h: 0.16,
      det_score: 0.94,
      quality_score: 0.85,
      cluster_eligible: true,
      person_id: 77,
      person_name: 'Bob',
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
      cluster_id: null,
      assignment_state: 'auto_assigned',
      crop_url: null,
      is_exemplar: false,
    },
  ],
};

const DETAIL_B: AssetDetail = {
  ...DETAIL_A,
  ...ASSET_B,
  loupe_url: '/media/loupe/102.webp',
  original_url: '/media/original/102.jpg',
  faces: [],
};

const SAMPLE_COLLECTION: CollectionOut = {
  id: 7,
  name: 'Tokyo Highlights',
  description: 'Autumn trip',
  kind: 'manual',
  asset_count: 12,
  cover_urls: ['/media/grid/101.webp'],
  updated_at: '2024-11-20T00:00:00Z',
};

function makeBaseProps() {
  return {
    summary: ASSET_A,
    detail: DETAIL_A,
    loadingDetail: false,
    index: 0,
    totalCount: 2,
    hasPrev: false,
    hasNext: true,
    inspectorOpen: true,
    playToggleSeq: 0,
    onClose: vi.fn(),
    onPrev: vi.fn(),
    onNext: vi.fn(),
    onToggleInspector: vi.fn(),
    onRate: vi.fn(),
    onFlag: vi.fn(),
    onSaveCaption: vi.fn().mockResolvedValue(undefined),
    onRetagVlm: vi.fn().mockResolvedValue(undefined),
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('LoupeSmarts UX Enhancements', () => {
  it('wires clickable Inspector tags, camera, lens, date, location, GPS, Show in Folders, Copy path, and People pills', async () => {
    const onFilterTimeline = vi.fn();
    const onOpenInFolders = vi.fn();
    const onOpenOnMap = vi.fn();
    const onOpenPerson = vi.fn();

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    render(
      <LoupeView
        {...makeBaseProps()}
        facesOverlayOpen={false}
        onFilterTimeline={onFilterTimeline}
        onOpenInFolders={onOpenInFolders}
        onOpenOnMap={onOpenOnMap}
        onOpenPerson={onOpenPerson}
      />,
    );

    // Show in Folders
    fireEvent.click(screen.getByTestId('inspector-show-in-folders-btn'));
    expect(onOpenInFolders).toHaveBeenCalledWith(3, '2024/Japan');

    // Copy path
    fireEvent.click(screen.getByTestId('inspector-copy-path-btn'));
    expect(writeText).toHaveBeenCalledWith('2024/Japan/DSC01024.JPG');
    expect(await screen.findByText('Copied')).toBeInTheDocument();

    // People pills visible in Inspector even when face overlay & zoom strip are off (deduplicated)
    const peopleSection = screen.getByTestId('inspector-people-section');
    expect(peopleSection).toHaveTextContent('Alice');
    expect(peopleSection).toHaveTextContent('Bob');
    fireEvent.click(screen.getByTestId('inspector-person-pill-42'));
    expect(onOpenPerson).toHaveBeenCalledWith(42);

    // Capture date -> year filter
    fireEvent.click(screen.getByTestId('inspector-date-filter-btn'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ year: 2024 });

    // Camera & Lens -> timeline filters
    fireEvent.click(screen.getByTestId('inspector-camera-filter-btn'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ camera: 'ILCE-7M4' });

    fireEvent.click(screen.getByTestId('inspector-lens-filter-btn'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ lens: 'FE 35mm F1.4 GM' });

    // Location Country & City -> timeline filters
    fireEvent.click(screen.getByTestId('inspector-location-country-btn'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ country: 'Japan' });

    fireEvent.click(screen.getByTestId('inspector-location-city-btn'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ city: 'Shibuya' });

    // GPS -> MapView jump
    fireEvent.click(screen.getByTestId('inspector-gps-btn'));
    expect(onOpenOnMap).toHaveBeenCalledWith(35.6595, 139.7004, 101);

    // #tag chip -> timeline filter
    fireEvent.click(screen.getByTestId('inspector-tag-neon'));
    expect(onFilterTimeline).toHaveBeenCalledWith({ tag: 'neon' });
  });

  it('supports Fit / 100% / 200% zoom, wheel zoom, drag-to-pan, and resets zoom on asset change', () => {
    const props = makeBaseProps();
    const { rerender } = render(<LoupeView {...props} />);

    const zoomBox = screen.getByTestId('loupe-zoom-container');
    expect(zoomBox).toHaveAttribute('data-zoom-scale', '1');

    // Toggle 100% and 200%
    fireEvent.click(screen.getByTestId('loupe-zoom-100'));
    expect(zoomBox).toHaveAttribute('data-zoom-scale', '2');
    expect(zoomBox.style.transform).toContain('scale(2)');

    // Drag to pan while zoomed
    fireEvent.pointerDown(zoomBox, { clientX: 100, clientY: 100 });
    fireEvent.pointerMove(zoomBox, { clientX: 145, clientY: 80 });
    fireEvent.pointerUp(zoomBox);
    expect(zoomBox.style.transform).toContain('translate3d(45px, -20px, 0)');

    fireEvent.click(screen.getByTestId('loupe-zoom-200'));
    expect(zoomBox).toHaveAttribute('data-zoom-scale', '4');

    // Wheel zoom out steps down
    fireEvent.wheel(screen.getByTestId('loupe-stage'), { deltaY: 100 });
    expect(Number(zoomBox.getAttribute('data-zoom-scale'))).toBeLessThan(4);

    // Stepping to another asset resets zoom & pan back to Fit (1)
    rerender(<LoupeView {...props} index={1} summary={ASSET_B} detail={DETAIL_B} />);
    const nextZoomBox = screen.getByTestId('loupe-zoom-container');
    expect(nextZoomBox).toHaveAttribute('data-zoom-scale', '1');
    expect(nextZoomBox.style.transform).toBe('');
  });

  it('toggles live parametric \\ compare between Original and Edited without a rendered variant, and resets sliders on double-click', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 101,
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

    render(<LoupeView {...makeBaseProps()} editModeOpen={true} onToggleEditMode={vi.fn()} />);

    const exposureSlider = (await screen.findByLabelText('Exposure')) as HTMLInputElement;
    fireEvent.change(exposureSlider, { target: { value: '1.5' } });
    expect(exposureSlider.value).toBe('1.5');

    // Live parametric preview active -> shows "Edited" badge & CSS filter
    expect(screen.getByTestId('parametric-compare-badge')).toHaveTextContent('Edited');
    const img = screen.getByAltText('DSC01024.JPG') as HTMLImageElement;
    expect(img.style.filter).toContain('brightness(');

    // Press '\' -> shows "Original" badge and removes parametric CSS filter
    fireEvent.keyDown(window, { key: '\\' });
    expect(screen.getByTestId('parametric-compare-badge')).toHaveTextContent('Original');
    expect(img.style.filter).toBe('');

    // Press '\' again -> restores "Edited" badge and live parametric CSS filter
    fireEvent.keyDown(window, { key: '\\' });
    expect(screen.getByTestId('parametric-compare-badge')).toHaveTextContent('Edited');
    expect(img.style.filter).toContain('brightness(');

    // Double-click slider resets Exposure to 0
    fireEvent.doubleClick(exposureSlider);
    expect(exposureSlider.value).toBe('0');

    // Double-click label also resets Contrast to 0
    const contrastSlider = screen.getByLabelText('Contrast') as HTMLInputElement;
    fireEvent.change(contrastSlider, { target: { value: '35' } });
    expect(contrastSlider.value).toBe('35');
    fireEvent.doubleClick(screen.getByText('Contrast'));
    expect(contrastSlider.value).toBe('0');
  });

  it('auto-saves dirty parametric edits when stepping to next photo and shows "Edits saved" toast', async () => {
    vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
      asset_id: 101,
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
    const saveSpy = vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 10,
      asset_id: 101,
      version: 1,
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, vibrance: 24 },
      source: 'user',
      is_active: true,
      created_at: '2026-12-23T17:30:00Z',
    });

    const props = makeBaseProps();
    render(<LoupeView {...props} editModeOpen={true} onToggleEditMode={vi.fn()} />);

    const vibranceSlider = (await screen.findByLabelText('Vibrance')) as HTMLInputElement;
    fireEvent.change(vibranceSlider, { target: { value: '24' } });

    // Step Next without clicking "Save Edit"
    fireEvent.click(screen.getByRole('button', { name: 'Next photo' }));

    expect(props.onNext).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(101, {
        recipe: expect.objectContaining({ vibrance: 24 }),
      });
    });
    expect(await screen.findByTestId('loupe-autosave-toast')).toHaveTextContent('Edits saved');
  });

  it('saves caption immediately on Ctrl+Enter and on blur when modified, without double-saving', async () => {
    const props = makeBaseProps();
    render(<LoupeView {...props} />);

    const textarea = screen.getByLabelText('Caption') as HTMLTextAreaElement;

    // Modify and press Ctrl+Enter
    fireEvent.change(textarea, { target: { value: 'Updated via shortcut' } });
    fireEvent.keyDown(textarea, { key: 'Enter', ctrlKey: true });

    await waitFor(() => {
      expect(props.onSaveCaption).toHaveBeenCalledWith('Updated via shortcut');
    });
    expect(props.onSaveCaption).toHaveBeenCalledTimes(1);

    // Blurring without further changes should NOT double-save
    fireEvent.blur(textarea);
    expect(props.onSaveCaption).toHaveBeenCalledTimes(1);

    // Modifying again and blurring saves automatically
    fireEvent.change(textarea, { target: { value: 'Updated on blur' } });
    fireEvent.blur(textarea);
    await waitFor(() => {
      expect(props.onSaveCaption).toHaveBeenCalledWith('Updated on blur');
    });
    expect(props.onSaveCaption).toHaveBeenCalledTimes(2);
  });

  it('uses responsive toolbar classes to preserve filename space and sets spellCheck={false} on export modal path inputs', () => {
    render(<LoupeView {...makeBaseProps()} />);

    // Secondary toolbar labels collapse below xl while filename stays min-w-0 truncate
    const filename = screen.getByTitle('2024/Japan/DSC01024.JPG');
    expect(filename.className).toContain('truncate');
    expect(screen.getByText('Find Similar').className).toContain('hidden xl:inline');
    expect(screen.getByText('Inspector').className).toContain('hidden xl:inline');

    // SaveVersionModal custom folder path input has spellCheck={false}
    render(
      <SaveVersionModal
        open={true}
        assetId={101}
        assetFilename="DSC01024.JPG"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByTestId('save-dest-custom_folder'));
    expect(screen.getByTestId('save-version-export-dir-input')).toHaveAttribute(
      'spellcheck',
      'false',
    );

    // XmpExportModal output directory input has spellCheck={false}
    render(<XmpExportModal open={true} assetIds={[101]} onClose={vi.fn()} />);
    expect(screen.getByLabelText('XMP output directory')).toHaveAttribute('spellcheck', 'false');

    // StaticGalleryModal output folder input has spellCheck={false}
    render(
      <StaticGalleryModal open={true} collection={SAMPLE_COLLECTION} onClose={vi.fn()} />,
    );
    expect(screen.getByLabelText('Output Folder')).toHaveAttribute('spellcheck', 'false');
  });

  it('polls async cloud_cleanup_nano completion, auto-switches to Before/After split view, and shows "AI cleanup ready" toast', async () => {
    vi.useFakeTimers();
    try {
      const editsSpy = vi
        .spyOn(apiClient, 'getAssetEdits')
        .mockResolvedValueOnce({
          asset_id: 101,
          active_stack: null,
          stack_history: [],
          proposals: [],
          variants: [],
          shadow_xmp_exists: false,
        })
        .mockResolvedValueOnce({
          asset_id: 101,
          active_stack: null,
          stack_history: [],
          proposals: [],
          variants: [
            {
              id: 505,
              asset_id: 101,
              variant_type: 'generative_cleanup',
              model_id: 'gemini-nano-banana-3',
              prompt_text: 'Remove trash can',
              is_active: true,
              variant_url: '/media/variant/505',
              created_at: '2026-12-23T17:40:00Z',
            },
          ],
          shadow_xmp_exists: false,
        });

      const onSetCompareMode = vi.fn();
      const props = makeBaseProps();
      const { rerender } = render(
        <LoupeView
          {...props}
          compareMode="original"
          onSetCompareMode={onSetCompareMode}
          lastCloudApproval={{
            approval_id: 99,
            job_id: 808,
            operation_type: 'cloud_cleanup_nano',
            asset_ids: [101],
            status: 'queued',
            expires_at: '2026-12-23T18:30:00Z',
            estimated_cost_usd: 0.05,
            model_id: 'gemini-nano-banana-3',
            proxy_tier: 'loupe_2560',
            max_proxy_long_edge: 2560,
            instruction_prompt: 'Remove trash can',
          }}
        />,
      );

      // Subtle pending pill shown immediately
      expect(screen.getByTestId('loupe-cleanup-pending-pill')).toHaveTextContent(
        'Generating AI cleanup…',
      );

      // First poll at 2.5s still has 0 variants
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2500);
      });
      expect(editsSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('loupe-cleanup-pending-pill')).toBeInTheDocument();

      // Second poll at 5s returns new variant -> auto-switches to split & shows toast
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2500);
      });
      expect(editsSpy).toHaveBeenCalledTimes(2);
      expect(onSetCompareMode).toHaveBeenCalledWith('split');
      expect(screen.getByTestId('loupe-autosave-toast')).toHaveTextContent('AI cleanup ready');
      expect(screen.queryByTestId('loupe-cleanup-pending-pill')).not.toBeInTheDocument();

      // When parent applies compareMode="split", BeforeAfterSlider renders with the new variant
      rerender(
        <LoupeView
          {...props}
          compareMode="split"
          onSetCompareMode={onSetCompareMode}
        />,
      );
      expect(screen.getByTestId('before-after-slider')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('requests /media/proxy/{id}/loupe_2560 first for burst frames and scales loupe-zoom-container to fill viewport at Fit', () => {
    const origResizeObserver = globalThis.ResizeObserver;
    let resizeCallback: ResizeObserverCallback | null = null;
    class MockResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        resizeCallback = cb;
      }
      observe(target: Element) {
        resizeCallback?.(
          [
            {
              target,
              contentRect: {
                width: 2400,
                height: 1600,
                top: 0,
                left: 0,
                bottom: 1600,
                right: 2400,
                x: 0,
                y: 0,
                toJSON: () => ({}),
              },
            } as ResizeObserverEntry,
          ],
          this as unknown as ResizeObserver,
        );
      }
      unobserve() {}
      disconnect() {}
    }
    globalThis.ResizeObserver = MockResizeObserver as unknown as typeof ResizeObserver;

    try {
      const props = makeBaseProps();
      const burstSummary = {
        ...props.summary,
        id: 201,
        filename: 'BURST_01.JPG',
        width: 4000,
        height: 3000,
        aspect_ratio: 4 / 3,
        burst_group_id: 77,
        grid_url: '/media/proxy/201/grid_640',
        micro_url: '/media/proxy/201/micro_320',
      };
      const burstDetail = {
        group: {
          id: 77,
          best_asset_id: 201,
          frame_count: 2,
          captured_start_utc: '2026-12-20T15:45:00Z',
          captured_end_utc: '2026-12-20T15:45:01Z',
        },
        frames: [
          { ...burstSummary, is_best: true },
          {
            ...burstSummary,
            id: 202,
            filename: 'BURST_02.JPG',
            grid_url: '/media/proxy/202/grid_640',
            micro_url: '/media/proxy/202/micro_320',
            is_best: false,
          },
        ],
      };

      render(
        <LoupeView
          {...props}
          summary={burstSummary}
          detail={{ ...props.detail!, ...burstSummary, loupe_url: '/media/proxy/201/loupe_2560' }}
          burstDetail={burstDetail}
        />,
      );

      // Stage measured 2400x1600 with 4:3 aspect ratio -> fitted container scales up to 2133x1600
      const zoomContainer = screen.getByTestId('loupe-zoom-container');
      expect(zoomContainer.style.width).toBe('2133px');
      expect(zoomContainer.style.height).toBe('1600px');

      // Primary image requests loupe_2560 first (with grid_640 progressive underlay)
      const primaryImg = within(zoomContainer).getByAltText('BURST_01.JPG') as HTMLImageElement;
      expect(primaryImg.src).toContain('/media/proxy/201/loupe_2560');
      const underlayImg = within(zoomContainer).getByTestId(
        'loupe-preview-underlay',
      ) as HTMLImageElement;
      expect(underlayImg.src).toContain('/media/proxy/201/grid_640');
      expect(underlayImg.className).toContain('w-full h-full object-contain');

      // After primary image loads, it uses w-full h-full object-contain inside the fitted box
      fireEvent.load(primaryImg);
      expect(within(zoomContainer).queryByTestId('loupe-preview-underlay')).not.toBeInTheDocument();
      expect(primaryImg.className).toContain('w-full h-full object-contain');
    } finally {
      globalThis.ResizeObserver = origResizeObserver;
    }
  });
});
