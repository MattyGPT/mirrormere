import React, { useEffect, useMemo, useRef, useState } from 'react';
import { studioApi } from '../api/studio';
import type { LutInfoOut, ParametricRecipe } from '../api/types';
import { buildGeometryTransform, buildParametricPreviewStyle } from './recipeUtils';
import {
  canProbeCanvasContext,
  createWebGLDarkroomEngine,
  MAX_LOCAL_MASKS,
  type WebGLDarkroomEngine,
} from './webglShader';

// Module-level LRU cache for 32^3 LUT RGB8 byte textures (98,304 bytes each)
const lutBytesCache = new Map<string, { bytes: Uint8Array; size: number }>();
const MAX_CACHED_LUTS = 16;

export function clearLutTextureCache(): void {
  lutBytesCache.clear();
}

export interface SampledPreviewPixels {
  rgba: Uint8ClampedArray;
  width: number;
  height: number;
}

export interface WebGLDarkroomCanvasProps {
  assetId: number;
  imageUrl: string;
  underlayUrl?: string | null;
  alt: string;
  recipe: ParametricRecipe;
  selectedLut?: LutInfoOut | null;
  bypassEdits?: boolean;
  showSharpenMask?: boolean;
  showClipping?: boolean;
  fittedBox?: { width: number; height: number } | null;
  imageAspectRatio?: number;
  onImageLoad?: (e: React.SyntheticEvent<HTMLImageElement>) => void;
  onImageError?: (url: string) => void;
  onUnderlayError?: (url: string) => void;
  onSampledPixels?: (pixels: SampledPreviewPixels) => void;
}

export function WebGLDarkroomCanvas({
  assetId,
  imageUrl,
  underlayUrl = null,
  alt,
  recipe,
  selectedLut = null,
  bypassEdits = false,
  showSharpenMask = false,
  showClipping = false,
  fittedBox = null,
  imageAspectRatio,
  onImageLoad,
  onImageError,
  onUnderlayError,
  onSampledPixels,
}: WebGLDarkroomCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const engineRef = useRef<WebGLDarkroomEngine | null>(null);
  const sampleCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const lastSampleTsRef = useRef<number>(0);

  const [webglReady, setWebglReady] = useState(false);
  const [imageUploaded, setImageUploaded] = useState(false);
  const [lutVersion, setLutVersion] = useState(0);
  const [maskVersion, setMaskVersion] = useState(0);

  // Initialize WebGL2 engine once and cleanly dispose on unmount (prevents GPU VRAM leaks!)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const engine = createWebGLDarkroomEngine(canvas);
    if (!engine) {
      setWebglReady(false);
      return;
    }
    engineRef.current = engine;
    setWebglReady(true);

    const handleContextLost = (e: Event) => {
      e.preventDefault();
      setWebglReady(false);
    };
    canvas.addEventListener('webglcontextlost', handleContextLost);

    return () => {
      canvas.removeEventListener('webglcontextlost', handleContextLost);
      engine.dispose();
      engineRef.current = null;
      setWebglReady(false);
      setImageUploaded(false);
    };
  }, []);

  // Reset uploaded texture flag whenever the displayed image URL changes
  useEffect(() => {
    setImageUploaded(false);
  }, [assetId, imageUrl]);

  // Fetch & upload real 32^3 3D LUT RGB8 texture bytes via studioApi.getLutTextureBytes
  useEffect(() => {
    const engine = engineRef.current;
    if (!engine || !webglReady) return;
    const lutId = recipe.lut_id;
    if (!lutId) {
      engine.clearLut3D();
      setLutVersion((v) => v + 1);
      return;
    }

    const cached = lutBytesCache.get(lutId);
    if (cached) {
      engine.uploadLut3D(cached.bytes, cached.size);
      setLutVersion((v) => v + 1);
      return;
    }

    const controller = new AbortController();
    let cancelled = false;
    studioApi
      .getLutTextureBytes(lutId, controller.signal)
      .then((res) => {
        if (cancelled || !engineRef.current) return;
        if (lutBytesCache.size >= MAX_CACHED_LUTS) {
          const oldest = lutBytesCache.keys().next().value;
          if (oldest) lutBytesCache.delete(oldest);
        }
        lutBytesCache.set(lutId, res);
        engineRef.current.uploadLut3D(res.bytes, res.size);
        setLutVersion((v) => v + 1);
      })
      .catch(() => {
        // Silently degrade if LUT texture cannot be loaded (e.g. offline/test)
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [recipe.lut_id, webglReady]);

  // Load up to 4 selective local mask alpha textures into WebGL2 slots 0..3
  const maskUrlsKey = useMemo(() => {
    const masks = (recipe.masks ?? []).slice(0, MAX_LOCAL_MASKS);
    return masks
      .map((m) => m.mask_url || `/media/mask/${assetId}/${m.mask_type}`)
      .join('|');
  }, [recipe.masks, assetId]);

  useEffect(() => {
    const engine = engineRef.current;
    if (!engine || !webglReady) return;
    const urls = maskUrlsKey ? maskUrlsKey.split('|') : [];
    for (let i = urls.length; i < MAX_LOCAL_MASKS; i += 1) {
      engine.clearMaskSlot(i);
    }
    if (urls.length === 0) {
      setMaskVersion((v) => v + 1);
      return;
    }

    let cancelled = false;
    urls.forEach((url, slot) => {
      if (typeof Image === 'undefined') return;
      const maskImg = new Image();
      maskImg.crossOrigin = 'anonymous';
      maskImg.onload = () => {
        if (cancelled || !engineRef.current) return;
        try {
          engineRef.current.uploadMaskTexture(slot, maskImg);
          setMaskVersion((v) => v + 1);
        } catch {
          // ignore tainted or empty mask
        }
      };
      maskImg.src = url;
    });

    return () => {
      cancelled = true;
    };
  }, [maskUrlsKey, webglReady]);

  // Upload primary HTMLImageElement to WebGL2 TEXTURE_2D on load
  const handleImgLoad = (e: React.SyntheticEvent<HTMLImageElement>) => {
    onImageLoad?.(e);
    const img = e.currentTarget;
    const engine = engineRef.current;
    const canvas = canvasRef.current;
    if (engine && canvas && webglReady && img.naturalWidth > 0 && img.naturalHeight > 0) {
      try {
        const targetW = Math.min(img.naturalWidth, 2560);
        const targetH = Math.max(1, Math.round((targetW / img.naturalWidth) * img.naturalHeight));
        if (canvas.width !== targetW || canvas.height !== targetH) {
          canvas.width = targetW;
          canvas.height = targetH;
        }
        engine.uploadImage(img, targetW, targetH);
        setImageUploaded(true);
      } catch {
        // Cross-origin or software fallback: keep <img> visible cleanly
        setImageUploaded(false);
      }
    }
  };

  // Render WebGL2 frame via requestAnimationFrame whenever recipe / LUT / masks / toggles change
  useEffect(() => {
    const engine = engineRef.current;
    const canvas = canvasRef.current;
    if (!engine || !canvas || !webglReady || !imageUploaded) return;

    let rafId = 0;
    const drawFrame = () => {
      try {
        engine.render(recipe, {
          bypass: bypassEdits,
          showSharpenMask,
          showClipping,
        });

        // Throttled downsampled pixel readback for live 256-bin Histogram + Vectorscope
        if (onSampledPixels) {
          const now = performance.now();
          if (now - lastSampleTsRef.current >= 80) {
            lastSampleTsRef.current = now;
            try {
              const sampleSide = 96;
              let sCanvas = sampleCanvasRef.current;
              if (!sCanvas) {
                sCanvas = document.createElement('canvas');
                sCanvas.width = sampleSide;
                sCanvas.height = sampleSide;
                sampleCanvasRef.current = sCanvas;
              }
              const ctx = canProbeCanvasContext(sCanvas)
                ? sCanvas.getContext('2d', { willReadFrequently: true })
                : null;
              if (ctx) {
                ctx.drawImage(canvas, 0, 0, sampleSide, sampleSide);
                const imgData = ctx.getImageData(0, 0, sampleSide, sampleSide);
                onSampledPixels({
                  rgba: imgData.data,
                  width: sampleSide,
                  height: sampleSide,
                });
              }
            } catch {
              // ignore readback errors on tainted canvas
            }
          }
        }
      } catch {
        // gracefully fall back to CSS image preview if WebGL render fails
        setImageUploaded(false);
      }
    };

    if (typeof requestAnimationFrame === 'function') {
      rafId = requestAnimationFrame(drawFrame);
    } else {
      drawFrame();
    }
    return () => {
      if (rafId && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafId);
      }
    };
  }, [
    recipe,
    bypassEdits,
    showSharpenMask,
    showClipping,
    webglReady,
    imageUploaded,
    lutVersion,
    maskVersion,
    onSampledPixels,
  ]);

  const resolvedAspectRatio = useMemo(() => {
    if (imageAspectRatio && Number.isFinite(imageAspectRatio) && imageAspectRatio > 0) {
      return imageAspectRatio;
    }
    if (fittedBox && fittedBox.width > 0 && fittedBox.height > 0) {
      return fittedBox.width / fittedBox.height;
    }
    return 1.5;
  }, [imageAspectRatio, fittedBox]);

  // CSS fallback style (used whenever WebGL2 is unavailable, e.g. jsdom or software browsers)
  const fallbackStyle = useMemo(
    () =>
      bypassEdits
        ? undefined
        : buildParametricPreviewStyle(recipe, selectedLut, resolvedAspectRatio),
    [bypassEdits, recipe, selectedLut, resolvedAspectRatio],
  );

  // Geometric CSS transform for live rotation/straighten (auto-inscribed!)/flip preview
  const { geometryTransformStyle, inscribedScale } = useMemo<{
    geometryTransformStyle: React.CSSProperties | undefined;
    inscribedScale: number;
  }>(() => {
    if (bypassEdits) return { geometryTransformStyle: undefined, inscribedScale: 1 };
    const { transform, inscribedScale: scale } = buildGeometryTransform(
      recipe,
      resolvedAspectRatio,
    );
    if (!transform) return { geometryTransformStyle: undefined, inscribedScale: 1 };
    return {
      geometryTransformStyle: {
        transform,
        transformOrigin: 'center center',
        transition: 'transform 100ms ease-out',
      },
      inscribedScale: scale,
    };
  }, [
    bypassEdits,
    recipe.rotation_90,
    recipe.straighten_deg,
    recipe.flip_h,
    recipe.flip_v,
    resolvedAspectRatio,
  ]);

  const showWebglCanvas = webglReady && imageUploaded;

  const sizeClass = fittedBox
    ? 'w-full h-full object-contain select-none block'
    : 'max-w-full max-h-[calc(100vh-110px)] object-contain select-none block';

  return (
    <>
      {underlayUrl && (
        <img
          key={`underlay-${assetId}-${underlayUrl}`}
          src={underlayUrl}
          alt=""
          aria-hidden="true"
          draggable={false}
          data-testid="loupe-preview-underlay"
          style={fallbackStyle}
          onError={() => onUnderlayError?.(underlayUrl)}
          className={sizeClass}
        />
      )}

      <img
        ref={imgRef}
        key={`primary-${assetId}`}
        src={imageUrl}
        alt={alt}
        crossOrigin={webglReady ? 'anonymous' : undefined}
        draggable={false}
        style={showWebglCanvas ? undefined : fallbackStyle}
        onLoad={handleImgLoad}
        onError={() => onImageError?.(imageUrl)}
        className={
          underlayUrl || showWebglCanvas
            ? 'absolute inset-0 w-full h-full object-contain select-none opacity-0 pointer-events-none'
            : sizeClass
        }
      />

      <canvas
        ref={canvasRef}
        data-testid="webgl-darkroom-canvas"
        data-webgl-active={showWebglCanvas ? 'true' : 'false'}
        data-sharpen-mask-mode={showSharpenMask ? 'true' : 'false'}
        data-clipping-zebras={showClipping ? 'true' : 'false'}
        data-straighten-scale={inscribedScale.toFixed(4)}
        style={geometryTransformStyle}
        className={
          showWebglCanvas
            ? `${sizeClass} pointer-events-none`
            : 'hidden'
        }
      />
    </>
  );
}
