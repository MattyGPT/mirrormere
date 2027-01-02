import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { studioApi } from '../../api/studio';
import {
  type AssetDetail,
  type AssetSummary,
  DEFAULT_PARAMETRIC_RECIPE,
  type ParametricRecipe,
} from '../../api/types';
import { LoupeView } from '../../views/LoupeView';
import { CropStraightenOverlay } from '../CropStraightenOverlay';
import {
  computeRgbHistogram256,
  computeVectorscopePoints,
  HistogramAndScopes,
} from '../HistogramAndScopes';
import {
  buildGeometryTransform,
  COPIED_RECIPE_STORAGE_KEY,
  computeBradfordWbMatrixColMajor,
  computeStraightenInscribedScale,
} from '../recipeUtils';
import {
  clearLutTextureCache,
  WebGLDarkroomCanvas,
} from '../WebGLDarkroomCanvas';
import {
  FRAGMENT_SHADER_SOURCE,
  VERTEX_SHADER_SOURCE,
  WebGLDarkroomEngine,
} from '../webglShader';

interface MockWebGL2Tracker {
  gl: WebGL2RenderingContext;
  uniform1iCalls: Map<string, number>;
  uniform1fCalls: Map<string, number>;
  texImage3DCalls: Array<{
    internalFormat: number;
    w: number;
    h: number;
    d: number;
    byteLength: number;
  }>;
  deletedTextures: number;
  deletedPrograms: number;
  deletedShaders: number;
  deletedBuffers: number;
  deletedVaos: number;
  drawCalls: number;
}

function createMockWebGL2Context(): MockWebGL2Tracker {
  const uniform1iCalls = new Map<string, number>();
  const uniform1fCalls = new Map<string, number>();
  const texImage3DCalls: MockWebGL2Tracker['texImage3DCalls'] = [];
  let locCounter = 1;
  const locNames = new Map<object, string>();

  const tracker: MockWebGL2Tracker = {
    gl: null as unknown as WebGL2RenderingContext,
    uniform1iCalls,
    uniform1fCalls,
    texImage3DCalls,
    deletedTextures: 0,
    deletedPrograms: 0,
    deletedShaders: 0,
    deletedBuffers: 0,
    deletedVaos: 0,
    drawCalls: 0,
  };

  const mockGl = {
    VERTEX_SHADER: 35633,
    FRAGMENT_SHADER: 35632,
    COMPILE_STATUS: 35713,
    LINK_STATUS: 35714,
    ARRAY_BUFFER: 34962,
    STATIC_DRAW: 35044,
    FLOAT: 5126,
    TEXTURE0: 33984,
    TEXTURE1: 33985,
    TEXTURE2: 33986,
    TEXTURE_2D: 3553,
    TEXTURE_3D: 32879,
    TEXTURE_MIN_FILTER: 10241,
    TEXTURE_MAG_FILTER: 10240,
    TEXTURE_WRAP_S: 10242,
    TEXTURE_WRAP_T: 10243,
    TEXTURE_WRAP_R: 32882,
    LINEAR: 9729,
    CLAMP_TO_EDGE: 33071,
    UNPACK_ALIGNMENT: 3317,
    UNPACK_FLIP_Y_WEBGL: 37440,
    RGBA: 6408,
    RGB: 6407,
    RGB8: 32849,
    UNSIGNED_BYTE: 5121,
    TRIANGLE_STRIP: 5,
    drawingBufferWidth: 1200,
    drawingBufferHeight: 800,
    createShader: vi.fn(() => ({ id: 'shader' })),
    shaderSource: vi.fn(),
    compileShader: vi.fn(),
    getShaderParameter: vi.fn(() => true),
    getShaderInfoLog: vi.fn(() => ''),
    deleteShader: vi.fn(() => {
      tracker.deletedShaders += 1;
    }),
    createProgram: vi.fn(() => ({ id: 'program' })),
    attachShader: vi.fn(),
    linkProgram: vi.fn(),
    getProgramParameter: vi.fn(() => true),
    getProgramInfoLog: vi.fn(() => ''),
    deleteProgram: vi.fn(() => {
      tracker.deletedPrograms += 1;
    }),
    useProgram: vi.fn(),
    createVertexArray: vi.fn(() => ({ id: 'vao' })),
    bindVertexArray: vi.fn(),
    deleteVertexArray: vi.fn(() => {
      tracker.deletedVaos += 1;
    }),
    createBuffer: vi.fn(() => ({ id: 'vbo' })),
    bindBuffer: vi.fn(),
    bufferData: vi.fn(),
    deleteBuffer: vi.fn(() => {
      tracker.deletedBuffers += 1;
    }),
    getAttribLocation: vi.fn(() => 0),
    enableVertexAttribArray: vi.fn(),
    vertexAttribPointer: vi.fn(),
    createTexture: vi.fn(() => ({ id: `tex-${Math.random()}` })),
    activeTexture: vi.fn(),
    bindTexture: vi.fn(),
    texParameteri: vi.fn(),
    pixelStorei: vi.fn(),
    texImage2D: vi.fn(),
    texImage3D: vi.fn(
      (
        _target: number,
        _level: number,
        internalFormat: number,
        w: number,
        h: number,
        d: number,
        _border: number,
        _format: number,
        _type: number,
        data: Uint8Array | null,
      ) => {
        texImage3DCalls.push({
          internalFormat,
          w,
          h,
          d,
          byteLength: data?.byteLength ?? 0,
        });
      },
    ),
    deleteTexture: vi.fn(() => {
      tracker.deletedTextures += 1;
    }),
    getUniformLocation: vi.fn((_prog: unknown, name: string) => {
      const loc = { id: locCounter++ };
      locNames.set(loc, name);
      return loc;
    }),
    uniform1i: vi.fn((loc: object | null, val: number) => {
      if (loc && locNames.has(loc)) uniform1iCalls.set(locNames.get(loc)!, val);
    }),
    uniform1f: vi.fn((loc: object | null, val: number) => {
      if (loc && locNames.has(loc)) uniform1fCalls.set(locNames.get(loc)!, val);
    }),
    uniform2f: vi.fn(),
    uniform3f: vi.fn(),
    uniform3fv: vi.fn(),
    uniform4f: vi.fn(),
    uniform4fv: vi.fn(),
    uniformMatrix3fv: vi.fn(),
    viewport: vi.fn(),
    drawArrays: vi.fn(() => {
      tracker.drawCalls += 1;
    }),
  };

  tracker.gl = mockGl as unknown as WebGL2RenderingContext;
  return tracker;
}

const SAMPLE_PHOTO: AssetSummary = {
  id: 950,
  library_id: 1,
  rel_path: '2026/Dolomites/DSC_0950.ARW',
  filename: 'DSC_0950.ARW',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2026-07-14T18:45:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: true,
  location_short: 'Dolomites, Italy',
  scene_summary: 'Alpine sunset ridge',
  blurhash_or_color: '#1e2030',
  micro_url: '/media/micro/950.webp',
  grid_url: '/media/grid/950.webp',
};

const SAMPLE_DETAIL: AssetDetail = {
  ...SAMPLE_PHOTO,
  loupe_url: '/media/loupe/950.webp',
  original_url: '/media/original/950.jpg',
  live_video_url: null,
  byte_size: 42_000_000,
  metadata: {
    camera_make: 'Sony',
    camera_model: 'ILCE-7RV',
    lens_model: 'FE 24-70mm F2.8 GM II',
    focal_length_mm: 35,
    aperture: 5.6,
    shutter_speed: '1/125',
    iso: 3200,
    gps_lat: 46.5405,
    gps_lon: 12.1357,
  },
  location: {
    country: 'Italy',
    region: 'Veneto',
    city: 'Cortina',
    locality: 'Tre Cime',
    source: 'gps',
  },
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [],
};

function stubCommonDarkroomApis() {
  vi.spyOn(apiClient, 'getAssetEdits').mockResolvedValue({
    asset_id: 950,
    active_stack: null,
    stack_history: [],
    proposals: [],
    variants: [],
    shadow_xmp_exists: false,
  });
  vi.spyOn(apiClient, 'getLuts').mockResolvedValue({
    items: [
      {
        id: 'film_portra_subtle',
        name: 'Warm Portra',
        description: 'Warm skin-safe look',
        category: 'color_negative',
        is_builtin: true,
        preview_swatches: ['#D8A47F', '#E8C59E', '#7B8C7A'],
      },
    ],
  });
  vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
    edit_count: 10,
    ready: true,
    min_edits_recommended: 5,
    median_recipe: null,
    style_summary: 'Natural linear film look.',
    top_luts: [],
  });
  vi.spyOn(studioApi, 'getAiDenoiseStatus').mockResolvedValue({
    asset_id: 950,
    status: 'none',
    model_id: null,
    amount: 65,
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
}

function makeLoupeProps(overrides: Partial<Parameters<typeof LoupeView>[0]> = {}) {
  return {
    summary: SAMPLE_PHOTO,
    detail: SAMPLE_DETAIL,
    loadingDetail: false,
    index: 0,
    totalCount: 3,
    hasPrev: false,
    hasNext: true,
    inspectorOpen: true,
    editModeOpen: true,
    playToggleSeq: 0,
    onClose: vi.fn(),
    onPrev: vi.fn(),
    onNext: vi.fn(),
    onToggleInspector: vi.fn(),
    onToggleEditMode: vi.fn(),
    onRate: vi.fn(),
    onFlag: vi.fn(),
    onSaveCaption: vi.fn(),
    onRetagVlm: vi.fn(),
    ...overrides,
  };
}

beforeEach(() => {
  clearLutTextureCache();
  sessionStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('WebGL2 Linear Darkroom Engine & Canvas', () => {
  it('compiles GLSL ES 3.00 shaders, uploads 32^3 LUT RGB8 bytes, sets uniforms (Sharpen Mask & Clipping), and disposes all GPU resources cleanly', () => {
    expect(VERTEX_SHADER_SOURCE.startsWith('#version 300 es')).toBe(true);
    expect(FRAGMENT_SHADER_SOURCE.startsWith('#version 300 es')).toBe(true);
    expect(FRAGMENT_SHADER_SOURCE).toContain('precision highp sampler3D;');
    expect(FRAGMENT_SHADER_SOURCE).toContain('uniform sampler3D u_lutTex;');
    expect(FRAGMENT_SHADER_SOURCE).toContain('u_showSharpenMask');
    expect(FRAGMENT_SHADER_SOURCE).toContain('u_showClipping');

    const tracker = createMockWebGL2Context();
    const engine = new WebGLDarkroomEngine(tracker.gl);

    // Upload real 32^3 * 3 = 98,304 RGB8 bytes 3D LUT
    const lutBytes = new Uint8Array(32 * 32 * 32 * 3);
    engine.uploadLut3D(lutBytes, 32);
    expect(tracker.texImage3DCalls.some((c) => c.w === 32 && c.h === 32 && c.d === 32 && c.byteLength === 98304)).toBe(true);

    const recipe: ParametricRecipe = {
      ...DEFAULT_PARAMETRIC_RECIPE,
      exposure_ev: 1.2,
      contrast: 15,
      temp_shift: 20,
      lut_id: 'film_portra_subtle',
      lut_strength: 0.85,
      sharpen_amount: 45,
      sharpen_masking: 60,
    };

    engine.render(recipe, { showSharpenMask: true, showClipping: true });
    expect(tracker.drawCalls).toBe(1);
    expect(tracker.uniform1fCalls.get('u_exposureEv')).toBeCloseTo(1.2);
    expect(tracker.uniform1iCalls.get('u_useLut')).toBe(1);
    expect(tracker.uniform1iCalls.get('u_showSharpenMask')).toBe(1);
    expect(tracker.uniform1iCalls.get('u_showClipping')).toBe(1);

    // Bradford WB identity check at neutral & non-identity when warmed
    const idMat = computeBradfordWbMatrixColMajor(0, 0, null);
    expect(Array.from(idMat)).toEqual([1, 0, 0, 0, 1, 0, 0, 0, 1]);
    const warmMat = computeBradfordWbMatrixColMajor(40, 0, null);
    expect(warmMat[0]).toBeGreaterThan(1.0); // red channel boosted when warming

    // Dispose cleans up image + 3D LUT + 4 local masks (6 textures), program, 2 shaders, VBO, VAO
    engine.dispose();
    expect(tracker.deletedTextures).toBe(6);
    expect(tracker.deletedPrograms).toBe(1);
    expect(tracker.deletedShaders).toBe(2);
    expect(tracker.deletedBuffers).toBe(1);
    expect(tracker.deletedVaos).toBe(1);
  });

  it('WebGLDarkroomCanvas loads 32^3 LUT via studioApi.getLutTextureBytes when WebGL2 is available, disposes on unmount, and degrades cleanly without console errors when unavailable', async () => {
    const consoleErrSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    // 1. Unavailable WebGL2 (default jsdom) -> graceful <img> CSS fallback with ZERO console errors
    const { unmount: unmountFallback } = render(
      <WebGLDarkroomCanvas
        assetId={950}
        imageUrl="/media/loupe/950.webp"
        alt="DSC_0950.ARW"
        recipe={{ ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.8 }}
      />,
    );
    const fallbackImg = screen.getByAltText('DSC_0950.ARW') as HTMLImageElement;
    expect(fallbackImg.style.filter).toContain('brightness(');
    expect(screen.getByTestId('webgl-darkroom-canvas')).toHaveAttribute('data-webgl-active', 'false');
    expect(consoleErrSpy).not.toHaveBeenCalled();
    unmountFallback();

    // 2. WebGL2 available -> fetches 98,304-byte LUT texture and disposes GPU textures on unmount
    const tracker = createMockWebGL2Context();
    const getCtxSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockImplementation((kind: string) =>
        kind === 'webgl2' ? (tracker.gl as unknown as RenderingContext) : null,
      );
    const lutFetchSpy = vi.spyOn(studioApi, 'getLutTextureBytes').mockResolvedValue({
      bytes: new Uint8Array(98304),
      size: 32,
    });

    const { unmount } = render(
      <WebGLDarkroomCanvas
        assetId={950}
        imageUrl="/media/loupe/950.webp"
        alt="DSC_0950.ARW"
        recipe={{
          ...DEFAULT_PARAMETRIC_RECIPE,
          lut_id: 'film_portra_subtle',
          lut_strength: 0.9,
        }}
        showSharpenMask={true}
        showClipping={true}
      />,
    );

    await waitFor(() => {
      expect(lutFetchSpy).toHaveBeenCalledWith('film_portra_subtle', expect.any(AbortSignal));
    });
    expect(tracker.texImage3DCalls.some((c) => c.byteLength === 98304)).toBe(true);
    expect(screen.getByTestId('webgl-darkroom-canvas')).toHaveAttribute(
      'data-sharpen-mask-mode',
      'true',
    );
    expect(screen.getByTestId('webgl-darkroom-canvas')).toHaveAttribute(
      'data-clipping-zebras',
      'true',
    );

    unmount();
    expect(tracker.deletedTextures).toBe(6);
    expect(tracker.deletedPrograms).toBe(1);
    getCtxSpy.mockRestore();
  });
});

describe('Histogram, Vectorscope, Crop & Auto-Horizon', () => {
  it('computes 256-bin RGB+Luminance histogram, clipping flags, vectorscope points, and toggles collapsible Vectorscope & Clipping Zebras', () => {
    // 2 black clipped pixels, 2 white clipped pixels, 2 mid-red pixels
    const rgba = new Uint8ClampedArray([
      0, 0, 0, 255,
      1, 1, 1, 255,
      255, 255, 255, 255,
      254, 254, 254, 255,
      200, 40, 40, 255,
      180, 60, 50, 255,
    ]);
    const hist = computeRgbHistogram256(rgba);
    expect(hist.r).toHaveLength(256);
    expect(hist.g).toHaveLength(256);
    expect(hist.b).toHaveLength(256);
    expect(hist.luma).toHaveLength(256);
    expect(hist.hasLowClip).toBe(true);
    expect(hist.hasHighClip).toBe(true);

    const pts = computeVectorscopePoints(rgba, 100);
    expect(pts.length).toBe(6);
    expect(pts[4]!.cr).toBeGreaterThan(0.15); // red pixel has positive Cr

    const onToggleClipping = vi.fn();
    render(
      <HistogramAndScopes
        imageUrl={null}
        recipe={DEFAULT_PARAMETRIC_RECIPE}
        sampledPixels={{ rgba, width: 3, height: 2 }}
        showClipping={false}
        onToggleClipping={onToggleClipping}
      />,
    );

    fireEvent.click(screen.getByTestId('toggle-clipping-zebras'));
    expect(onToggleClipping).toHaveBeenCalledTimes(1);

    expect(screen.queryByTestId('vectorscope-canvas')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('toggle-vectorscope'));
    expect(screen.getByTestId('vectorscope-canvas')).toBeInTheDocument();
  });

  it('applies 1-click Auto-Horizon via studioApi.batchAutoHorizon and updates interactive crop box & aspect ratio', async () => {
    stubCommonDarkroomApis();
    const horizonSpy = vi.spyOn(studioApi, 'batchAutoHorizon').mockResolvedValue({
      items: [{ asset_id: 950, angle_deg: 2.4, confidence: 0.91, applied: false }],
      applied_count: 0,
    });

    render(<LoupeView {...makeLoupeProps()} />);

    fireEvent.click(screen.getByTestId('auto-horizon-btn'));
    await waitFor(() => {
      expect(horizonSpy).toHaveBeenCalledWith({ asset_ids: [950], apply: false });
    });
    expect(await screen.findByTestId('auto-horizon-note')).toHaveTextContent('+2.4°');
    expect((screen.getByLabelText('Straighten') as HTMLInputElement).value).toBe('2.4');

    // Interactive Crop overlay + 16:9 aspect preset
    fireEvent.click(screen.getByTestId('toggle-crop-overlay-btn'));
    expect(screen.getByTestId('crop-straighten-hud')).toBeInTheDocument();
    expect(screen.getByTestId('crop-handle-se')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('crop-aspect-16:9'));
    const cropOverlay = screen.getByTestId('loupe-crop-overlay');
    expect(cropOverlay.style.height).not.toBe('100%');
  });
});

describe('V5 Develop Accordions, History Stack, Auto-Commit & Viewport Features', () => {
  it('runs DeepPRIME-class AI Denoise, exports 16-bit Linear DNG, manages Presets & sessionStorage Copy/Paste, and manages Virtual Copies', async () => {
    stubCommonDarkroomApis();

    const denoiseSpy = vi.spyOn(studioApi, 'requestAiDenoise').mockResolvedValue({
      asset_id: 950,
      status: 'cached',
      model_id: 'nafnet_raw_denoise',
      amount: 72,
      provider: 'CUDAExecutionProvider',
      width: 6000,
      height: 4000,
      gain_scale: 1.0,
      elapsed_ms: 412,
      job_id: null,
      created_at: '2026-12-30T10:00:00Z',
    });
    const dngSpy = vi.spyOn(studioApi, 'exportLinearDng').mockResolvedValue({
      asset_id: 950,
      output_path: '/exports/DSC_0950_denoised.dng',
      filename: 'DSC_0950_denoised.dng',
      width: 6000,
      height: 4000,
      byte_size: 28_500_000,
      model_id: 'nafnet_raw_denoise',
    });
    const createPresetSpy = vi.spyOn(studioApi, 'createEditPreset').mockResolvedValue({
      id: 7,
      slug: 'alpine-house',
      name: 'Alpine House',
      category: 'custom',
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.6 },
      is_house_style: true,
      created_at: '2026-12-30T10:01:00Z',
      updated_at: '2026-12-30T10:01:00Z',
    });
    const createCopySpy = vi.spyOn(studioApi, 'createVirtualCopy').mockResolvedValue({
      id: 19,
      asset_id: 950,
      label: 'B&W Print',
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, saturation: -100 },
      is_active: true,
      created_at: '2026-12-30T10:02:00Z',
      updated_at: '2026-12-30T10:02:00Z',
    });

    render(<LoupeView {...makeLoupeProps()} />);

    // 1. AI Noise Reduction accordion
    fireEvent.click(screen.getByTestId('accordion-toggle-ai-denoise'));
    fireEvent.change(screen.getByTestId('denoise-luminance-slider'), { target: { value: '72' } });
    fireEvent.click(screen.getByTestId('run-ai-denoise-btn'));

    await waitFor(() => {
      expect(denoiseSpy).toHaveBeenCalledWith(
        950,
        expect.objectContaining({ amount: 72, apply_to_stack: true }),
      );
    });
    expect(await screen.findByTestId('denoise-provider-badge')).toHaveTextContent(
      'CUDAExecutionProvider · 412ms',
    );

    fireEvent.click(screen.getByTestId('export-linear-dng-btn'));
    await waitFor(() => expect(dngSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId('dng-export-success')).toHaveTextContent(
      'DSC_0950_denoised.dng',
    );

    // 2. Presets & Copy/Paste Settings via sessionStorage['mm_copied_recipe']
    fireEvent.change(screen.getByLabelText('Exposure'), { target: { value: '0.6' } });
    fireEvent.click(screen.getByTestId('accordion-toggle-presets'));
    fireEvent.click(screen.getByTestId('copy-settings-btn'));
    const stored = JSON.parse(sessionStorage.getItem(COPIED_RECIPE_STORAGE_KEY) || '{}');
    expect(stored.exposure_ev).toBe(0.6);

    fireEvent.change(screen.getByTestId('new-preset-name-input'), {
      target: { value: 'Alpine House' },
    });
    fireEvent.click(screen.getByTestId('preset-house-style-checkbox'));
    fireEvent.click(screen.getByTestId('save-preset-btn'));
    await waitFor(() => {
      expect(createPresetSpy).toHaveBeenCalledWith(
        expect.objectContaining({ name: 'Alpine House', is_house_style: true }),
      );
    });
    expect(await screen.findByTestId('preset-pill-7')).toHaveTextContent('Alpine House');

    // 3. Virtual Copies accordion
    fireEvent.click(screen.getByTestId('accordion-toggle-virtual-copies'));
    fireEvent.change(screen.getByTestId('virtual-copy-label-input'), {
      target: { value: 'B&W Print' },
    });
    fireEvent.click(screen.getByTestId('virtual-copy-create-btn'));
    await waitFor(() => {
      expect(createCopySpy).toHaveBeenCalledWith(
        950,
        expect.objectContaining({ label: 'B&W Print', activate: true }),
      );
    });
    expect(await screen.findByTestId('virtual-copy-19')).toHaveTextContent('B&W Print');
  });

  it('supports Alt-drag Sharpening Mask Mode, Click-to-Mask point-select, Spot Heal brush, and J Clipping Zebras shortcut', async () => {
    stubCommonDarkroomApis();
    const pointMaskSpy = vi.spyOn(studioApi, 'pointSelectMask').mockResolvedValue({
      asset_id: 950,
      mask_type: 'subject',
      mask_url: '/media/mask/950/subject',
      width: 600,
      height: 400,
      engine: 'mobilesam',
      created_at: '2026-12-30T10:05:00Z',
    });

    render(<LoupeView {...makeLoupeProps()} />);

    // Alt-drag over Sharpening Masking slider activates Sharpening Mask Preview badge & canvas attr
    fireEvent.click(screen.getByTestId('accordion-toggle-detail'));
    const maskSlider = screen.getByTestId('slider-sharpen_masking');
    fireEvent.pointerDown(maskSlider, { altKey: true });
    expect(screen.getByTestId('sharpen-mask-active-badge')).toBeInTheDocument();
    expect(screen.getByTestId('webgl-darkroom-canvas')).toHaveAttribute(
      'data-sharpen-mask-mode',
      'true',
    );
    fireEvent.pointerUp(maskSlider);
    expect(screen.queryByTestId('sharpen-mask-active-badge')).not.toBeInTheDocument();

    // Press 'J' to toggle Clipping Zebras
    fireEvent.keyDown(window, { key: 'j' });
    expect(screen.getByTestId('clipping-zebras-active-badge')).toBeInTheDocument();
    expect(screen.getByTestId('webgl-darkroom-canvas')).toHaveAttribute(
      'data-clipping-zebras',
      'true',
    );

    // Click-to-Mask interactive point-select
    fireEvent.click(screen.getByTestId('mask-point-select-toggle'));
    const zoomContainer = screen.getByTestId('loupe-zoom-container');
    vi.spyOn(zoomContainer, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 600,
      right: 1000,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    fireEvent.pointerDown(zoomContainer, { clientX: 500, clientY: 300, shiftKey: false });
    await waitFor(() => {
      expect(pointMaskSpy).toHaveBeenCalledWith(950, {
        points: [{ x: 0.5, y: 0.5, label: 1 }],
        mask_type: 'subject',
      });
    });
    expect(await screen.findByTestId('loupe-mask-ruby-overlay')).toBeInTheDocument();

    // Spot Heal brush appends stroke on click
    fireEvent.click(screen.getByTestId('accordion-toggle-spot-heal'));
    fireEvent.click(screen.getByTestId('spot-heal-toggle-btn'));
    fireEvent.pointerDown(zoomContainer, { clientX: 250, clientY: 150 });
    expect(await screen.findByTestId('spot-heal-overlay')).toBeInTheDocument();
    expect(screen.getByTestId('spot-heal-undo-btn')).toHaveTextContent('Undo Last (1)');
  });

  it('maintains Undo/Redo History Stack (Ctrl+Z / Ctrl+Shift+Z), History tab snapshot jump, and 750ms debounced auto-commit', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    stubCommonDarkroomApis();
    const saveSpy = vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 33,
      asset_id: 950,
      version: 1,
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 1.0, contrast: 25 },
      source: 'user',
      is_active: true,
      created_at: '2026-12-30T10:10:00Z',
    });

    render(<LoupeView {...makeLoupeProps()} />);
    await screen.findByTestId('lut-card-film_portra_subtle');

    const expSlider = screen.getByLabelText('Exposure') as HTMLInputElement;
    const contrastSlider = screen.getByLabelText('Contrast') as HTMLInputElement;

    fireEvent.change(expSlider, { target: { value: '1' } });
    fireEvent.change(contrastSlider, { target: { value: '25' } });
    expect(expSlider.value).toBe('1');
    expect(contrastSlider.value).toBe('25');

    // Ctrl+Z undoes Contrast back to 0 while keeping Exposure at 1
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    expect(contrastSlider.value).toBe('0');
    expect(expSlider.value).toBe('1');

    // Ctrl+Shift+Z redoes Contrast back to 25
    fireEvent.keyDown(window, { key: 'Z', ctrlKey: true, shiftKey: true });
    expect(contrastSlider.value).toBe('25');

    // 750ms debounced auto-commit persists edits & displays Saved pill
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800);
    });
    expect(saveSpy).toHaveBeenCalledWith(950, {
      recipe: expect.objectContaining({ exposure_ev: 1, contrast: 25 }),
    });
    expect(screen.getByTestId('develop-autosave-pill')).toHaveTextContent('Saved');

    // Switch to History tab in unified docked inspector and click Initial State (step 0)
    fireEvent.click(screen.getByTestId('inspector-tab-history'));
    expect(screen.getByTestId('loupe-history-panel')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('history-step-0'));

    // Switch to AI tab, then back to Develop to confirm Exposure jumped back to 0
    fireEvent.click(screen.getByTestId('inspector-tab-ai'));
    expect(screen.getByTestId('loupe-ai-tab')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('inspector-tab-develop'));
    expect((screen.getByLabelText('Exposure') as HTMLInputElement).value).toBe('0');
  });

  it('supports True 1:1 Native Pixel Zoom swapping to original_url, Video proxy fallback, and Motion Photo playback', () => {
    stubCommonDarkroomApis();

    // 1. 1:1 Native Pixel Zoom swaps to original_url on 100% zoom or pressing 'z' (no faces)
    const { rerender } = render(
      <LoupeView {...makeLoupeProps({ editModeOpen: false, inspectorOpen: false })} />,
    );
    const zoomBox = screen.getByTestId('loupe-zoom-container');
    expect(zoomBox).toHaveAttribute('data-native-original', 'false');

    fireEvent.keyDown(window, { key: 'z' });
    expect(zoomBox).toHaveAttribute('data-zoom-scale', '2');
    expect(zoomBox).toHaveAttribute('data-native-original', 'true');
    const primaryImg = screen.getByAltText('DSC_0950.ARW') as HTMLImageElement;
    expect(primaryImg.src).toContain('/media/original/950.jpg');

    // 2. Motion Photo badge + hover/click video player
    const motionSummary: AssetSummary = {
      ...SAMPLE_PHOTO,
      id: 951,
      filename: 'PXL_MOTION.JPG',
      has_motion_photo: true,
      motion_video_url: '/media/motion-video/951',
    };
    rerender(
      <LoupeView
        {...makeLoupeProps({
          summary: motionSummary,
          detail: { ...SAMPLE_DETAIL, ...motionSummary },
          editModeOpen: false,
          inspectorOpen: false,
        })}
      />,
    );
    const motionBadge = screen.getByTestId('loupe-motion-badge');
    expect(motionBadge).toHaveTextContent('MOTION');
    fireEvent.click(motionBadge);
    const motionVideo = screen.getByTestId('loupe-motion-video-player') as HTMLVideoElement;
    expect(motionVideo.src).toContain('/media/motion-video/951');

    // 3. Video plays /media/video-proxy/{id} first and falls back to original_url on error
    const videoSummary: AssetSummary = {
      ...SAMPLE_PHOTO,
      id: 952,
      filename: 'CLIP_952.MOV',
      media_type: 'video',
      video_proxy_url: '/media/video-proxy/952',
    };
    rerender(
      <LoupeView
        {...makeLoupeProps({
          summary: videoSummary,
          detail: {
            ...SAMPLE_DETAIL,
            ...videoSummary,
            original_url: '/media/original/952.mov',
          },
          editModeOpen: false,
          inspectorOpen: false,
        })}
      />,
    );
    let videoEl = screen.getByTestId('loupe-video-player') as HTMLVideoElement;
    expect(videoEl.src).toContain('/media/video-proxy/952');
    expect(videoEl.src).not.toContain('format=webm');
    fireEvent.error(videoEl);
    videoEl = screen.getByTestId('loupe-video-player') as HTMLVideoElement;
    expect(videoEl.src).toContain('/media/video-proxy/952?format=webm');
    fireEvent.error(videoEl);
    videoEl = screen.getByTestId('loupe-video-player') as HTMLVideoElement;
    expect(videoEl.src).toContain('/media/original/952.mov');
  });

  it('supports Tone Curve SVG preview, 8-channel HSL Color Mixer, 3-Way Color Grading Wheels, Effects, and Clone Stamp with Alt+click source', async () => {
    stubCommonDarkroomApis();
    const saveSpy = vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 44,
      asset_id: 950,
      version: 1,
      recipe: DEFAULT_PARAMETRIC_RECIPE,
      source: 'user',
      is_active: true,
      created_at: '2026-12-30T10:20:00Z',
    });

    render(<LoupeView {...makeLoupeProps()} />);
    await screen.findByTestId('lut-card-film_portra_subtle');

    // Tone Curve accordion
    fireEvent.click(screen.getByTestId('accordion-toggle-tone-curve'));
    expect(screen.getByTestId('tone-curve-svg')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Curve Highlights'), { target: { value: '30' } });

    // 8-channel HSL Color Mixer accordion
    fireEvent.click(screen.getByTestId('accordion-toggle-hsl'));
    fireEvent.click(screen.getByTestId('hsl-swatch-blue'));
    fireEvent.change(screen.getByLabelText('HSL Blue Saturation'), { target: { value: '-25' } });

    // 3-Way Color Grading Wheels accordion
    fireEvent.click(screen.getByTestId('accordion-toggle-color-grading'));
    fireEvent.change(screen.getByTestId('color-wheel-shadows-lum'), { target: { value: '12' } });
    fireEvent.change(screen.getByLabelText('Color Grading Balance'), { target: { value: '-20' } });

    // Effects accordion (Vignette & Film Grain)
    fireEvent.click(screen.getByTestId('accordion-toggle-effects'));
    fireEvent.change(screen.getByLabelText('Vignette Amount'), { target: { value: '-35' } });
    fireEvent.change(screen.getByLabelText('Grain Amount'), { target: { value: '22' } });

    // Clone Stamp mode: Alt+click sets source, click places clone stroke
    fireEvent.click(screen.getByTestId('accordion-toggle-spot-heal'));
    fireEvent.click(screen.getByTestId('spot-mode-clone'));
    const zoomContainer = screen.getByTestId('loupe-zoom-container');
    vi.spyOn(zoomContainer, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 500,
      right: 1000,
      bottom: 500,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    fireEvent.pointerDown(zoomContainer, { clientX: 200, clientY: 100, altKey: true });
    fireEvent.pointerDown(zoomContainer, { clientX: 600, clientY: 250, altKey: false });

    // Save Edit verifies full v5 recipe payload
    fireEvent.click(screen.getByRole('button', { name: /Save Edit/i }));
    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(950, {
        recipe: expect.objectContaining({
          tone_curve: expect.objectContaining({ highlights: 30 }),
          hsl_adjustments: expect.objectContaining({
            blue: expect.objectContaining({ saturation: -25 }),
          }),
          color_grading: expect.objectContaining({
            balance: -20,
            shadows: expect.objectContaining({ luminance: 12 }),
          }),
          vignette_amount: -35,
          grain_amount: 22,
          spot_heals: [
            expect.objectContaining({
              mode: 'clone',
              x: 0.6,
              y: 0.5,
              source_x: 0.2,
              source_y: 0.2,
            }),
          ],
        }),
      });
    });
  });

  it('supports DxO-style Smart Lighting, ClearView Plus, Lens Optics & Sharpness, 1-click House Style pinning, and inline Edit History jump-back', async () => {
    stubCommonDarkroomApis();
    vi.spyOn(apiClient, 'getTasteProfile').mockResolvedValue({
      edit_count: 6,
      ready: true,
      min_edits_recommended: 3,
      median_recipe: {
        ...DEFAULT_PARAMETRIC_RECIPE,
        contrast: 8,
        highlights: -14,
        shadows: 10,
      },
      style_summary: 'Crisp highlights (-14), lifted shadows (+10)',
      top_luts: [],
    });
    vi.spyOn(apiClient, 'getAssetLensOptics').mockResolvedValue({
      asset_id: 950,
      matched: true,
      profile_name: 'Sony FE 70-200mm F2.8 GM OSS II',
      source: 'builtin',
      has_distortion: true,
      has_tca: true,
      has_vignetting: true,
      recommended_sharpness: 42,
      focal_length_mm: 135,
      aperture: 2.8,
      camera_make: 'SONY',
      camera_model: 'ILCE-7CR',
      lens_model: 'FE 70-200mm F2.8 GM OSS II',
      iso: 400,
    });
    const autoDevSpy = vi.spyOn(apiClient, 'autoDevelopAsset').mockResolvedValue({
      asset_id: 950,
      recipe: {
        ...DEFAULT_PARAMETRIC_RECIPE,
        exposure_ev: 0.3,
        smart_lighting: 32,
        clearview_plus: 18,
      },
      reason: 'Smart Lighting + ClearView Plus',
      ranked_lut_ids: [],
      metrics: { smart_lighting: 32, clearview_plus: 18 },
    });
    const createPresetSpy = vi.spyOn(studioApi, 'createEditPreset').mockResolvedValue({
      id: 99,
      slug: 'my_house_style',
      name: 'My House Style',
      category: 'house_style',
      recipe: DEFAULT_PARAMETRIC_RECIPE,
      is_house_style: true,
      created_at: '2027-01-02T12:00:00Z',
      updated_at: '2027-01-02T12:00:00Z',
    });

    render(<LoupeView {...makeLoupeProps()} />);
    await screen.findByTestId('lut-card-film_portra_subtle');

    // 1. Smart Auto Enhance calls autoDevelopAsset without forcing a film LUT
    fireEvent.click(screen.getByTestId('auto-develop-local-btn'));
    await waitFor(() => {
      expect(autoDevSpy).toHaveBeenCalledWith(
        950,
        expect.objectContaining({ include_film_look: false, auto_optics: false }),
      );
    });
    expect((screen.getByLabelText('Smart Lighting') as HTMLInputElement).value).toBe('32');
    expect((screen.getByLabelText('ClearView Plus') as HTMLInputElement).value).toBe('18');

    // 2. 1-click "Set as House Style" promotes My Darkroom Style to a pinned House Style preset
    const pinBtn = await screen.findByTestId('pin-darkroom-house-style-btn');
    fireEvent.click(pinBtn);
    await waitFor(() => {
      expect(createPresetSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'My House Style',
          is_house_style: true,
        }),
      );
    });

    // 3. Optics & Lens Corrections accordion shows matched Sony profile & Auto Optics enables it
    fireEvent.click(screen.getByTestId('accordion-toggle-lens-optics'));
    expect(await screen.findByTestId('lens-optics-profile-name')).toHaveTextContent(
      'Sony FE 70-200mm F2.8 GM OSS II',
    );
    fireEvent.click(screen.getByTestId('auto-optics-btn'));
    expect(screen.getByTestId('lens-correction-toggle')).toBeChecked();
    expect((screen.getByTestId('lens-sharpness-slider') as HTMLInputElement).value).toBe('42');

    // 4. Inline collapsible Edit History inside Develop lets user jump back to step 0
    fireEvent.click(screen.getByTestId('accordion-toggle-inline-history'));
    expect(screen.getByTestId('inline-history-list')).toHaveTextContent('Auto Optics');
    fireEvent.click(screen.getByTestId('inline-history-step-0'));
    expect((screen.getByLabelText('Smart Lighting') as HTMLInputElement).value).toBe('0');
    expect(screen.getByTestId('lens-correction-toggle')).not.toBeChecked();
  });

  it('commits edits directly to JPEG on disk with safety backup, resets sliders to 0, and supports 1-click Restore Original', async () => {
    stubCommonDarkroomApis();
    vi.spyOn(apiClient, 'saveAssetEdits').mockResolvedValue({
      id: 77,
      asset_id: 950,
      version: 1,
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.5 },
      source: 'user',
      is_active: true,
      created_at: '2027-01-02T14:00:00Z',
    });
    let committedBackup = false;
    vi.spyOn(apiClient, 'getAssetEdits').mockImplementation(async () => ({
      asset_id: 950,
      active_stack: null,
      stack_history: [],
      proposals: [],
      variants: [],
      shadow_xmp_exists: false,
      active_cloud_jobs: [],
      has_original_backup: committedBackup,
    }));
    const commitSpy = vi.spyOn(apiClient, 'commitAssetEdits').mockImplementation(async () => {
      committedBackup = true;
      return {
        asset_id: 950,
        filename: 'DSC_0950.JPG',
        saved_path: '/photos/DSC_0950.JPG',
        format: 'jpeg',
        width: 4000,
        height: 3000,
        byte_size: 2_500_000,
        software_tag: 'Mirrormere',
        backup_path: '/data/replaced_originals/950/abc_DSC_0950.JPG',
        has_original_backup: true,
        edit_proxy_rev: 3,
        active_stack: null,
      };
    });
    const restoreSpy = vi.spyOn(apiClient, 'restoreAssetOriginal').mockImplementation(async () => {
      committedBackup = false;
      return {
        asset_id: 950,
        filename: 'DSC_0950.JPG',
        restored_path: '/photos/DSC_0950.JPG',
        width: 4000,
        height: 3000,
        byte_size: 2_400_000,
        edit_proxy_rev: 4,
        active_stack: null,
      };
    });

    const props = makeLoupeProps();
    render(
      <LoupeView
        {...props}
        summary={{ ...props.summary, filename: 'DSC_0950.JPG' }}
        detail={{ ...props.detail!, filename: 'DSC_0950.JPG' }}
      />,
    );
    await screen.findByTestId('lut-card-film_portra_subtle');

    // Make an edit -> Commit to File becomes enabled
    fireEvent.change(screen.getByLabelText('Exposure'), { target: { value: '0.5' } });
    const commitBtn = screen.getByTestId('commit-to-file-btn');
    expect(commitBtn).not.toBeDisabled();
    fireEvent.click(commitBtn);

    // Inline confirmation opens with safety backup checked by default
    expect(screen.getByTestId('commit-keep-backup-checkbox')).toBeChecked();
    fireEvent.click(screen.getByTestId('confirm-commit-to-file-btn'));

    await waitFor(() => {
      expect(commitSpy).toHaveBeenCalledWith(950, {
        confirm: true,
        keep_backup: true,
        append_mirrormere_exif: true,
        quality: 95,
      });
    });

    // Sliders reset cleanly to 0 (zero double-bake) & Restore Original banner appears
    await waitFor(() => {
      expect((screen.getByLabelText('Exposure') as HTMLInputElement).value).toBe('0');
    });
    const restoreBtn = await screen.findByTestId('restore-original-btn');
    fireEvent.click(restoreBtn);
    fireEvent.click(screen.getByTestId('confirm-restore-original-btn'));
    await waitFor(() => {
      expect(restoreSpy).toHaveBeenCalledWith(950);
    });
  });

  it('auto-inscribes straighten to eliminate diagonal black wedges and supports R shortcut + top-bar Crop button', async () => {
    stubCommonDarkroomApis();

    // Pure geometry math verification (3:2 landscape, 2:3 portrait, 0° neutral)
    expect(computeStraightenInscribedScale(0, 1.5)).toBe(1);
    const scaleLandscape = computeStraightenInscribedScale(-1.5, 1.5);
    const scalePortrait = computeStraightenInscribedScale(1.5, 2 / 3);
    expect(scaleLandscape).toBeGreaterThan(1.038);
    expect(scaleLandscape).toBeCloseTo(scalePortrait, 5);

    const geom = buildGeometryTransform(
      { rotation_90: 0, straighten_deg: -1.5, flip_h: false, flip_v: false },
      1.5,
    );
    expect(geom.transform).toContain('scale(');
    expect(geom.transform).toContain('rotate(-1.5deg)');

    const onClose = vi.fn();
    const props = makeLoupeProps();
    render(
      <LoupeView
        {...props}
        editModeOpen={false}
        onToggleEditMode={undefined}
        onClose={onClose}
      />,
    );

    // Top toolbar Crop button exists even when Develop panel is closed
    const topCropBtn = screen.getByTestId('loupe-crop-btn');
    expect(topCropBtn).toBeInTheDocument();
    expect(screen.queryByTestId('crop-straighten-hud')).not.toBeInTheDocument();

    // Pressing 'r' opens Interactive Crop & Straighten HUD and activates Develop
    fireEvent.keyDown(window, { key: 'r' });
    expect(screen.getByTestId('crop-straighten-hud')).toBeInTheDocument();
    expect(screen.getByTestId('loupe-crop-overlay')).toBeInTheDocument();

    // Adjusting straighten dial scales the clipped canvas > 1.0 (zero black corners!) + shows Auto-fit badge
    fireEvent.change(screen.getByTestId('crop-straighten-dial'), { target: { value: '-1.5' } });
    expect(screen.getByTestId('crop-auto-inscribed-badge')).toBeInTheDocument();
    const canvas = screen.getByTestId('webgl-darkroom-canvas');
    expect(Number(canvas.getAttribute('data-straighten-scale'))).toBeGreaterThan(1.038);
    expect(screen.getByTestId('loupe-media-clip-frame').className).toContain('overflow-hidden');

    // Picking 16:9 from the HUD aspect selector updates crop box
    fireEvent.change(screen.getByTestId('crop-hud-aspect-select'), { target: { value: '16:9' } });
    expect(screen.getByTestId('loupe-crop-overlay').style.height).not.toBe('100%');

    // Pressing Escape while cropping exits Crop mode WITHOUT closing Loupe!
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('crop-straighten-hud')).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    // Outside Crop mode, the clipped media frame visually applies the cropped composition
    expect(screen.getByTestId('loupe-media-clip-frame')).toHaveAttribute('data-cropped', 'true');

    // Clicking the top-bar Crop button re-opens Crop mode, and Enter closes it cleanly
    fireEvent.click(screen.getByTestId('loupe-crop-btn'));
    expect(screen.getByTestId('crop-straighten-hud')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(screen.queryByTestId('crop-straighten-hud')).not.toBeInTheDocument();
  });

  it('reflects live Reject and Pick flag updates in Loupe toolbar and stage badge even on Burst group photos', async () => {
    stubCommonDarkroomApis();
    const baseProps = makeLoupeProps();
    const burstSummary: AssetSummary = {
      ...baseProps.summary,
      burst_group_id: 77,
      burst_count: 2,
      flag: 'none',
    };
    const burstDetail: AssetDetail = {
      ...baseProps.detail!,
      burst_group_id: 77,
      burst_count: 2,
      flag: 'none',
    };

    vi.spyOn(apiClient, 'getBurstGroup').mockResolvedValue({
      group: {
        id: 77,
        best_asset_id: 950,
        frame_count: 2,
        captured_start_utc: '2026-12-12T19:27:33Z',
        captured_end_utc: '2026-12-12T19:27:34Z',
        selection_source: 'heuristic',
        gemini_rationale: null,
      },
      frames: [
        { ...burstSummary, id: 950, flag: 'none', rating: 0, is_best: true },
        { ...burstSummary, id: 951, filename: 'DSC_0951.ARW', flag: 'none', rating: 0, is_best: false },
      ],
    });

    const onFlag = vi.fn();
    const { rerender } = render(
      <LoupeView {...baseProps} summary={burstSummary} detail={burstDetail} onFlag={onFlag} />,
    );

    // Wait until burst group snapshot is loaded (this previously shadowed live baseAsset.flag!)
    await waitFor(() => {
      expect(apiClient.getBurstGroup).toHaveBeenCalledWith(77);
    });

    const rejectBtn = screen.getByTestId('loupe-reject-btn');
    expect(rejectBtn).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByTestId('loupe-flag-badge')).not.toBeInTheDocument();

    // Clicking Reject triggers onFlag('reject') and parent prop update immediately turns button red + shows REJECTED pill
    fireEvent.click(rejectBtn);
    expect(onFlag).toHaveBeenCalledWith('reject');

    rerender(
      <LoupeView
        {...baseProps}
        summary={{ ...burstSummary, flag: 'reject' }}
        detail={{ ...burstDetail, flag: 'reject' }}
        onFlag={onFlag}
      />,
    );

    expect(screen.getByTestId('loupe-reject-btn')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('loupe-flag-badge')).toHaveTextContent(/Rejected/i);

    // Switching to Pick updates button & badge immediately too
    rerender(
      <LoupeView
        {...baseProps}
        summary={{ ...burstSummary, flag: 'pick' }}
        detail={{ ...burstDetail, flag: 'pick' }}
        onFlag={onFlag}
      />,
    );
    expect(screen.getByTestId('loupe-pick-btn')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('loupe-reject-btn')).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('loupe-flag-badge')).toHaveTextContent(/Picked/i);
  });

  it('defaults interactive crop aspect ratio to Original and constrains edge handle drags to Original when holding Ctrl or Alt in Free mode', () => {
    const onChangeRecipe = vi.fn();
    const { rerender } = render(
      <CropStraightenOverlay
        assetId={950}
        imageAspectRatio={1.5}
        recipe={{ ...DEFAULT_PARAMETRIC_RECIPE }}
        interactive={true}
        onChangeRecipe={onChangeRecipe}
      />,
    );

    // 1. Default crop aspect ratio is Original (not Free)
    const select = screen.getByTestId('crop-hud-aspect-select') as HTMLSelectElement;
    expect(select.value).toBe('original');

    // Mock bounding rect on the overlay parent container
    const boxEl = screen.getByTestId('loupe-crop-overlay');
    const containerEl = boxEl.parentElement!;
    vi.spyOn(containerEl, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      width: 600,
      height: 400,
      right: 600,
      bottom: 400,
      toJSON: () => ({}),
    });

    // 2. In default Original mode, dragging east edge handle inward shrinks height proportionally (crop_w === crop_h)
    const eastHandle = screen.getByTestId('crop-handle-e');
    fireEvent.pointerDown(eastHandle, { pointerId: 1, clientX: 600, clientY: 200 });
    fireEvent.pointerMove(containerEl, { pointerId: 1, clientX: 480, clientY: 200 });
    fireEvent.pointerUp(containerEl, { pointerId: 1 });
    expect(onChangeRecipe).toHaveBeenLastCalledWith(
      expect.objectContaining({ crop_w: 0.8, crop_h: 0.8, crop_y: 0.1 }),
    );

    // 3. Switch to Free mode: dragging east edge handle WITHOUT Ctrl/Alt changes ONLY width
    onChangeRecipe.mockClear();
    rerender(
      <CropStraightenOverlay
        assetId={950}
        imageAspectRatio={1.5}
        recipe={{ ...DEFAULT_PARAMETRIC_RECIPE, aspect_ratio: 'free' }}
        interactive={true}
        onChangeRecipe={onChangeRecipe}
      />,
    );
    expect((screen.getByTestId('crop-hud-aspect-select') as HTMLSelectElement).value).toBe('free');

    fireEvent.pointerDown(screen.getByTestId('crop-handle-e'), { pointerId: 2, clientX: 600, clientY: 200 });
    fireEvent.pointerMove(containerEl, { pointerId: 2, clientX: 480, clientY: 200 });
    fireEvent.pointerUp(containerEl, { pointerId: 2 });
    expect(onChangeRecipe).toHaveBeenLastCalledWith(
      expect.objectContaining({ crop_w: 0.8, crop_h: 1, crop_y: 0 }),
    );

    // 4. In Free mode, holding Ctrl (or Alt) while dragging east edge handle locks to Original ratio & shows badge!
    onChangeRecipe.mockClear();
    fireEvent.pointerDown(screen.getByTestId('crop-handle-e'), {
      pointerId: 3,
      clientX: 600,
      clientY: 200,
      ctrlKey: true,
    });
    fireEvent.pointerMove(containerEl, {
      pointerId: 3,
      clientX: 480,
      clientY: 200,
      ctrlKey: true,
    });
    expect(screen.getByTestId('crop-original-lock-badge')).toBeInTheDocument();
    expect(onChangeRecipe).toHaveBeenLastCalledWith(
      expect.objectContaining({ crop_w: 0.8, crop_h: 0.8, crop_y: 0.1 }),
    );
    fireEvent.pointerUp(containerEl, { pointerId: 3 });

    // Also verify Alt key works identically
    onChangeRecipe.mockClear();
    fireEvent.pointerDown(screen.getByTestId('crop-handle-w'), {
      pointerId: 4,
      clientX: 0,
      clientY: 200,
      altKey: true,
    });
    fireEvent.pointerMove(containerEl, {
      pointerId: 4,
      clientX: 120,
      clientY: 200,
      altKey: true,
    });
    expect(onChangeRecipe).toHaveBeenLastCalledWith(
      expect.objectContaining({ crop_x: 0.2, crop_w: 0.8, crop_h: 0.8, crop_y: 0.1 }),
    );
    fireEvent.pointerUp(containerEl, { pointerId: 4 });
  });

  it('unifies Apply My Style to apply the pinned House Style preset directly and falls back to adaptive matching when none is pinned', async () => {
    stubCommonDarkroomApis();
    const predictSpy = vi.spyOn(apiClient, 'predictTasteEdit').mockResolvedValue({
      asset_id: 950,
      recipe: { ...DEFAULT_PARAMETRIC_RECIPE, exposure_ev: 0.25, contrast: 8 },
      confidence: 0.9,
      reference_asset_ids: [1, 2, 3, 4, 5],
      explanation: 'Matched 5 similar accepted edits.',
    });
    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue([
      {
        id: 42,
        name: 'Garland House Style 2',
        slug: 'garland-house-style-2',
        category: 'custom',
        is_house_style: true,
        recipe: {
          ...DEFAULT_PARAMETRIC_RECIPE,
          exposure_ev: 0.35,
          contrast: 12,
          vibrance: 14,
        },
        created_at: '2027-01-02T12:00:00Z',
        updated_at: '2027-01-02T12:00:00Z',
      },
    ]);

    const props = makeLoupeProps();
    render(<LoupeView {...props} />);

    // Wait for pinned House Style preset to load in Basic Tone card
    await waitFor(() => {
      expect(screen.getByTestId('taste-profile-summary')).toHaveTextContent(
        'Garland House Style 2',
      );
    });

    // Clicking Apply My Style applies Garland House Style 2 directly (NOT predictTasteEdit!)
    fireEvent.click(screen.getByTestId('apply-my-style-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('taste-explanation')).toHaveTextContent(
        'Applied pinned House Style "Garland House Style 2".',
      );
    });
    expect(predictSpy).not.toHaveBeenCalled();
  });
});
