import type { LocalMaskAdjustment, ParametricRecipe, SpotHealStroke } from '../api/types';
import {
  computeBradfordWbMatrixColMajor,
  createDefaultColorGrading,
  createDefaultHsl,
  createDefaultToneCurve,
  HSL_CHANNEL_KEYS,
} from './recipeUtils';

export const MAX_LOCAL_MASKS = 4;
export const MAX_SPOT_HEALS = 16;

export const VERTEX_SHADER_SOURCE = `#version 300 es
precision highp float;

in vec2 a_pos;
out vec2 v_uv;

void main() {
  // Map clip space [-1, 1] to texture UV [0, 1] with top-left origin (no UNPACK_FLIP_Y needed)
  v_uv = vec2(a_pos.x * 0.5 + 0.5, 0.5 - a_pos.y * 0.5);
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

export const FRAGMENT_SHADER_SOURCE = `#version 300 es
precision highp float;
precision highp sampler3D;

in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_image;
uniform sampler3D u_lutTex;
uniform sampler2D u_maskTex0;
uniform sampler2D u_maskTex1;
uniform sampler2D u_maskTex2;
uniform sampler2D u_maskTex3;

uniform vec2 u_texelSize;
uniform int u_bypass;
uniform int u_showSharpenMask;
uniform int u_showClipping;

// Linear Tone & White Balance
uniform float u_exposureEv;
uniform mat3 u_wbMatrix;
uniform float u_contrast;
uniform float u_highlights;
uniform float u_shadows;
uniform float u_whites;
uniform float u_blacks;
uniform float u_smartLighting;
uniform float u_clearviewPlus;
uniform float u_lensSharpness;
uniform int u_lensCorrection;
uniform float u_lensVignetting;

// Parametric 4-zone Tone Curve
uniform vec4 u_toneCurve; // (shadows, darks, lights, highlights)

// 8-channel HSL Color Mixer: (hue, sat, lum) each in [-100, 100]
uniform vec3 u_hsl[8];
uniform int u_hasHsl;

// 3-Way Color Grading Wheels: (hueDeg, satPct, lumPct)
uniform vec3 u_gradeShadows;
uniform vec3 u_gradeMidtones;
uniform vec3 u_gradeHighlights;
uniform float u_gradeBlending;
uniform float u_gradeBalance;
uniform int u_hasGrading;

// Vibrance, Saturation, Dehaze, Clarity, Texture, Defringe
uniform float u_vibrance;
uniform float u_saturation;
uniform float u_dehaze;
uniform float u_clarity;
uniform float u_texture;
uniform float u_defringe;

// Shadow-Tapered Unsharp Mask Sharpening
uniform float u_sharpenAmount;
uniform float u_sharpenRadius;
uniform float u_sharpenDetail;
uniform float u_sharpenMasking;

// Vignette & Film Grain
uniform float u_vignetteAmount;
uniform float u_vignetteMidpoint;
uniform float u_vignetteFeather;
uniform float u_grainAmount;
uniform float u_grainSize;
uniform float u_grainRoughness;

// 32^3 3D LUT
uniform int u_useLut;
uniform float u_lutSize;
uniform float u_lutStrength;

// Up to 4 selective local masks
// maskMeta[i] = (active, invert, exposureEv, contrast)
// maskTone[i] = (highlights, shadows, tempShift, saturation)
// maskDetail[i] = (vibrance, clarity, 0.0, 0.0)
uniform vec4 u_maskMeta[4];
uniform vec4 u_maskTone[4];
uniform vec4 u_maskDetail[4];

// Up to 16 live spot heal / clone strokes
// spotPos[i] = (x, y, radius, mode: 0=heal 1=clone)
// spotSrc[i] = (srcX, srcY, feather, opacity)
uniform int u_spotCount;
uniform vec4 u_spotPos[16];
uniform vec4 u_spotSrc[16];

// IEC 61966-2-1 sRGB <-> Linear Light
vec3 srgbToLinear(vec3 c) {
  vec3 cl = max(c, vec3(0.0));
  vec3 lo = cl / 12.92;
  vec3 hi = pow((cl + 0.055) / 1.055, vec3(2.4));
  return mix(hi, lo, lessThanEqual(cl, vec3(0.04045)));
}

vec3 linearToSrgb(vec3 c) {
  vec3 cl = clamp(c, 0.0, 1.0);
  vec3 lo = cl * 12.92;
  vec3 hi = 1.055 * pow(max(cl, vec3(1e-12)), vec3(1.0 / 2.4)) - 0.055;
  return mix(hi, lo, lessThanEqual(cl, vec3(0.0031308)));
}

float luma709(vec3 c) {
  return dot(c, vec3(0.2126, 0.7152, 0.0722));
}

// C1 Filmic Highlight Shoulder matching backend knee = 0.55
vec3 filmicShoulder(vec3 c) {
  const float knee = 0.55;
  const float headroom = 0.45;
  vec3 excess = max(c - knee, vec3(0.0));
  vec3 rolled = knee + headroom * (excess / (excess + headroom));
  return mix(c, rolled, greaterThan(c, vec3(knee)));
}

vec3 rgbToHsv(vec3 rgb) {
  float cmax = max(max(rgb.r, rgb.g), rgb.b);
  float cmin = min(min(rgb.r, rgb.g), rgb.b);
  float delta = cmax - cmin;
  float h = 0.0;
  if (delta > 1e-6) {
    if (cmax == rgb.r) {
      h = 60.0 * mod((rgb.g - rgb.b) / delta, 6.0);
    } else if (cmax == rgb.g) {
      h = 60.0 * (((rgb.b - rgb.r) / delta) + 2.0);
    } else {
      h = 60.0 * (((rgb.r - rgb.g) / delta) + 4.0);
    }
    h = mod(h + 360.0, 360.0);
  }
  float s = cmax > 1e-6 ? (delta / cmax) : 0.0;
  return vec3(h, s, cmax);
}

vec3 hsvToRgb(vec3 hsv) {
  float h = mod(hsv.x + 360.0, 360.0) / 60.0;
  float c = hsv.z * hsv.y;
  float x = c * (1.0 - abs(mod(h, 2.0) - 1.0));
  float m = hsv.z - c;
  vec3 rgb = vec3(0.0);
  if (h < 1.0) rgb = vec3(c, x, 0.0);
  else if (h < 2.0) rgb = vec3(x, c, 0.0);
  else if (h < 3.0) rgb = vec3(0.0, c, x);
  else if (h < 4.0) rgb = vec3(0.0, x, c);
  else if (h < 5.0) rgb = vec3(x, 0.0, c);
  else rgb = vec3(c, 0.0, x);
  return clamp(rgb + m, 0.0, 1.0);
}

vec3 wheelTintRgb(float hueDeg, float satPct) {
  float rad = radians(hueDeg);
  float strength = (satPct / 100.0) * 0.22;
  vec3 v = vec3(
    cos(rad),
    cos(rad - 2.0943951),
    cos(rad + 2.0943951)
  );
  v -= vec3(luma709(v));
  return v * strength;
}

float hash12(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

vec3 sampleBaseColor(vec2 uv) {
  vec3 col = texture(u_image, uv).rgb;
  // Live Spot-Heal / Clone Stamp preview in source space
  for (int i = 0; i < 16; i++) {
    if (i >= u_spotCount) break;
    vec4 sp = u_spotPos[i];
    vec4 ss = u_spotSrc[i];
    float dist = length(uv - sp.xy);
    float rad = max(0.002, sp.z);
    float feather = clamp(ss.z, 0.0, 1.0);
    if (dist < rad * (1.0 + feather)) {
      float alpha = 1.0 - smoothstep(rad * (1.0 - feather * 0.5), rad * (1.0 + feather * 0.5), dist);
      alpha *= clamp(ss.w, 0.0, 1.0);
      vec3 patchCol;
      if (sp.w > 0.5) {
        vec2 offset = ss.xy - sp.xy;
        patchCol = texture(u_image, clamp(uv + offset, vec2(0.0), vec2(1.0))).rgb;
      } else {
        // Fast surrounding ring interpolation approximating Telea heal in real time
        vec2 dir = dist > 1e-4 ? normalize(uv - sp.xy) : vec2(1.0, 0.0);
        float ring = rad * 1.35;
        vec3 s1 = texture(u_image, clamp(sp.xy + dir * ring, vec2(0.0), vec2(1.0))).rgb;
        vec3 s2 = texture(u_image, clamp(sp.xy - dir * ring, vec2(0.0), vec2(1.0))).rgb;
        vec2 perp = vec2(-dir.y, dir.x);
        vec3 s3 = texture(u_image, clamp(sp.xy + perp * ring, vec2(0.0), vec2(1.0))).rgb;
        vec3 s4 = texture(u_image, clamp(sp.xy - perp * ring, vec2(0.0), vec2(1.0))).rgb;
        patchCol = 0.25 * (s1 + s2 + s3 + s4);
      }
      col = mix(col, patchCol, alpha);
    }
  }
  return col;
}

float sampleLumaQuick(vec2 uv) {
  return luma709(texture(u_image, clamp(uv, vec2(0.0), vec2(1.0))).rgb);
}

vec3 applyLocalMaskAdj(vec3 baseCol, float maskAlpha, vec4 meta, vec4 tone, vec4 detail) {
  if (meta.x < 0.5) return baseCol;
  float alpha = meta.y > 0.5 ? (1.0 - maskAlpha) : maskAlpha;
  if (alpha <= 1e-4) return baseCol;

  vec3 edited = baseCol;
  // Exposure
  if (abs(meta.z) > 1e-4) {
    vec3 lin = srgbToLinear(edited) * clamp(pow(2.0, meta.z), 0.125, 8.0);
    edited = linearToSrgb(filmicShoulder(lin));
  }
  // Highlights & Shadows
  float ly = luma709(edited);
  if (abs(tone.x) > 1e-3) {
    float hw = smoothstep(0.45, 0.95, ly);
    edited = clamp(edited + (tone.x / 100.0) * 0.25 * hw, 0.0, 1.0);
  }
  if (abs(tone.y) > 1e-3) {
    float sw = 1.0 - smoothstep(0.05, 0.55, ly);
    edited = clamp(edited + (tone.y / 100.0) * 0.25 * sw, 0.0, 1.0);
  }
  // Contrast
  if (abs(meta.w) > 1e-3) {
    float c = clamp(meta.w / 100.0, -1.0, 1.0) * 0.48;
    edited = clamp(edited + edited * (1.0 - edited) * (edited - 0.5) * 4.0 * c, 0.0, 1.0);
  }
  // Temp warmth shift
  if (abs(tone.z) > 1e-3) {
    float t = (tone.z / 100.0) * 0.12;
    edited = clamp(vec3(edited.r * (1.0 + t), edited.g, edited.b * (1.0 - t)), 0.0, 1.0);
  }
  // Vibrance & Saturation
  if (abs(detail.x) > 1e-3 || abs(tone.w) > 1e-3) {
    float lum = luma709(edited);
    float cmax = max(max(edited.r, edited.g), edited.b);
    float cmin = min(min(edited.r, edited.g), edited.b);
    float sat = cmax - cmin;
    float boost = (1.0 + (detail.x / 100.0) * (1.0 - sat)) * max(0.0, 1.0 + tone.w / 100.0);
    edited = clamp(vec3(lum) + (edited - vec3(lum)) * boost, 0.0, 1.0);
  }
  // Local Clarity
  if (abs(detail.y) > 1e-3) {
    float cBlur = 0.25 * (
      sampleLumaQuick(v_uv + vec2(u_texelSize.x * 4.0, 0.0)) +
      sampleLumaQuick(v_uv - vec2(u_texelSize.x * 4.0, 0.0)) +
      sampleLumaQuick(v_uv + vec2(0.0, u_texelSize.y * 4.0)) +
      sampleLumaQuick(v_uv - vec2(0.0, u_texelSize.y * 4.0))
    );
    float midW = clamp(4.0 * ly * (1.0 - ly), 0.0, 1.0);
    edited = clamp(edited + (ly - cBlur) * midW * (detail.y / 100.0) * 0.5, 0.0, 1.0);
  }

  return mix(baseCol, edited, clamp(alpha, 0.0, 1.0));
}

void main() {
  vec3 rawSrgb = sampleBaseColor(v_uv);

  if (u_bypass == 1) {
    fragColor = vec4(rawSrgb, 1.0);
    return;
  }

  // ==========================================================================
  // STAGE 1: LINEAR FLOAT LIGHT PIPELINE (matches linear_pipeline.py)
  // ==========================================================================
  vec3 lin = srgbToLinear(rawSrgb);

  // 1a. Exposure EV: pow(2.0, exposure_ev)
  if (abs(u_exposureEv) > 1e-4) {
    lin *= clamp(pow(2.0, u_exposureEv), 0.0625, 16.0);
  }

  // 1b. Bradford LMS Chromatic-Adaptation White Balance
  lin = max(u_wbMatrix * lin, vec3(0.0));

  // 1c. Highlights & Shadows log-luminance recovery in linear light
  if (abs(u_highlights) > 1e-3 || abs(u_shadows) > 1e-3) {
    float y = max(luma709(lin), 1e-4);
    // Approximate local base luminance via 4-tap wide neighborhood to reduce halos
    vec2 stepW = u_texelSize * 8.0;
    float yNbr = 0.25 * (
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(stepW.x, stepW.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(-stepW.x, stepW.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(stepW.x, -stepW.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(-stepW.x, -stepW.y), 0.0, 1.0)).rgb))
    ) * clamp(pow(2.0, u_exposureEv), 0.0625, 16.0);
    float yBase = max(mix(y, yNbr, 0.45), 1e-4);
    float yPerc = yBase / (yBase + 0.28);
    float deltaStops = 0.0;
    if (abs(u_highlights) > 1e-3) {
      float hiW = smoothstep(0.28, 0.84, yPerc);
      float hiStops = (u_highlights / 100.0) * (u_highlights < 0.0 ? 1.65 : 1.05);
      deltaStops += hiStops * hiW;
    }
    if (abs(u_shadows) > 1e-3) {
      float shW = (1.0 - smoothstep(0.05, 0.62, yPerc)) * smoothstep(0.0005, 0.012, yBase);
      float shStops = (u_shadows / 100.0) * 1.45;
      deltaStops += shStops * shW;
    }
    float ratio = clamp(exp2(deltaStops), 0.05, 8.0);
    lin *= ratio;
  }

  // 1c-bis. DxO-style Smart Lighting (Local Dynamic-Range Optimizer in Linear Light)
  if (u_smartLighting > 1e-3) {
    float sl = clamp(u_smartLighting / 100.0, 0.0, 1.0);
    float ySl = max(luma709(lin), 1e-4);
    vec2 slStep = u_texelSize * 12.0;
    float yNbrSl = 0.25 * (
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(slStep.x, slStep.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(-slStep.x, slStep.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(slStep.x, -slStep.y), 0.0, 1.0)).rgb)) +
      luma709(srgbToLinear(texture(u_image, clamp(v_uv + vec2(-slStep.x, -slStep.y), 0.0, 1.0)).rgb))
    ) * clamp(pow(2.0, u_exposureEv), 0.0625, 16.0);
    float yLocal = max(mix(ySl, yNbrSl, 0.65), 1e-4);
    float yP = yLocal / (yLocal + 0.26);
    float shadowLift = (1.0 - smoothstep(0.06, 0.56, yP)) * smoothstep(0.0008, 0.015, yLocal);
    float hiTame = smoothstep(0.48, 0.90, yP);
    float slStops = sl * (0.95 * shadowLift - 0.65 * hiTame);
    lin *= clamp(exp2(slStops), 0.40, 2.45);
  }

  // 1c-ter. Subtle real-time Optical Vignetting compensation preview in Linear Light
  if (u_lensCorrection == 1 && u_lensVignetting > 1e-3) {
    vec2 cp = v_uv * 2.0 - 1.0;
    float r2 = clamp(dot(cp, cp) * 0.5, 0.0, 1.0);
    float vigAmt = clamp(u_lensVignetting / 100.0, 0.0, 1.5);
    float vigGain = 1.0 + vigAmt * (0.16 * r2 + 0.14 * r2 * r2);
    lin *= vigGain;
  }

  // 1d. Filmic highlight shoulder rolloff
  if (u_exposureEv > 1e-4 || max(max(lin.r, lin.g), lin.b) > 1.0001) {
    lin = filmicShoulder(lin);
  }

  // ==========================================================================
  // STAGE 2: CONTINUOUS FLOAT PERCEPTUAL SPACE (zero 8-bit quantization)
  // ==========================================================================
  vec3 col = linearToSrgb(clamp(lin, 0.0, 1.0));

  // 2a. Whites & Blacks endpoints
  if (abs(u_whites) > 1e-3 || abs(u_blacks) > 1e-3) {
    float blackPt = -(u_blacks / 100.0) * 0.12;
    float whitePt = 1.0 - (u_whites / 100.0) * 0.12;
    float span = max(0.15, whitePt - blackPt);
    col = clamp((col - blackPt) / span, 0.0, 1.0);
  }

  // 2b. Midtone-anchored Contrast S-curve
  if (abs(u_contrast) > 1e-3) {
    float cRaw = clamp(u_contrast / 100.0, -1.0, 1.0);
    float cFactor = cRaw * (cRaw > 0.0 ? 0.48 : 0.88);
    col = clamp(col + col * (1.0 - col) * (col - 0.5) * 4.0 * cFactor, 0.0, 1.0);
  }

  // 2c. Parametric 4-zone Tone Curve
  if (dot(abs(u_toneCurve), vec4(1.0)) > 1e-3) {
    vec3 anchor = col * (1.0 - col) * 4.0;
    vec3 wSh = exp(-pow((col - 0.14) / 0.14, vec3(2.0))) * anchor;
    vec3 wDk = exp(-pow((col - 0.36) / 0.18, vec3(2.0))) * anchor;
    vec3 wLt = exp(-pow((col - 0.64) / 0.18, vec3(2.0))) * anchor;
    vec3 wHi = exp(-pow((col - 0.86) / 0.14, vec3(2.0))) * anchor;
    vec3 tcDelta =
      (u_toneCurve.x / 100.0 * 0.16) * wSh +
      (u_toneCurve.y / 100.0 * 0.16) * wDk +
      (u_toneCurve.z / 100.0 * 0.16) * wLt +
      (u_toneCurve.w / 100.0 * 0.16) * wHi;
    col = clamp(col + tcDelta, 0.0, 1.0);
  }

  // 2d. Dehaze (atmospheric dark-channel veil recovery/addition)
  if (abs(u_dehaze) > 1e-3) {
    float amt = clamp(u_dehaze / 100.0, -1.0, 1.0);
    if (amt < 0.0) {
      float veil = abs(amt) * 0.32;
      col = clamp(col * (1.0 - veil) + vec3(0.88) * veil, 0.0, 1.0);
    } else {
      vec2 dStep = u_texelSize * 6.0;
      float d0 = min(min(col.r, col.g), col.b);
      vec3 n1 = texture(u_image, clamp(v_uv + vec2(dStep.x, 0.0), 0.0, 1.0)).rgb;
      vec3 n2 = texture(u_image, clamp(v_uv - vec2(dStep.x, 0.0), 0.0, 1.0)).rgb;
      vec3 n3 = texture(u_image, clamp(v_uv + vec2(0.0, dStep.y), 0.0, 1.0)).rgb;
      vec3 n4 = texture(u_image, clamp(v_uv - vec2(0.0, dStep.y), 0.0, 1.0)).rgb;
      float darkCh = min(d0, min(
        min(min(n1.r, n1.g), n1.b),
        min(min(min(n2.r, n2.g), n2.b), min(min(min(n3.r, n3.g), n3.b), min(min(n4.r, n4.g), n4.b)))
      ));
      vec3 airlight = vec3(0.90);
      float t = clamp(1.0 - 0.68 * amt * (darkCh / 0.90), 0.22, 1.0);
      col = clamp((col - airlight) / t + airlight, 0.0, 1.0);
    }
  }

  // 2d-bis. DxO ClearView Plus (Skin-Safe Dark-Channel Haze Removal + Micro-Contrast)
  if (u_clearviewPlus > 1e-3) {
    float cv = clamp(u_clearviewPlus / 100.0, 0.0, 1.0);
    vec3 cvHsv = rgbToHsv(col);
    // Protect warm portrait skin hues (8°..46°, moderate saturation)
    float hueDist = min(abs(cvHsv.x - 24.0), 360.0 - abs(cvHsv.x - 24.0));
    float skinMask = (1.0 - smoothstep(14.0, 26.0, hueDist)) *
      smoothstep(0.10, 0.24, cvHsv.y) * (1.0 - smoothstep(0.60, 0.80, cvHsv.y));
    float effCv = cv * (1.0 - 0.68 * skinMask);

    vec2 cvStep = u_texelSize * 6.0;
    float d0c = min(min(col.r, col.g), col.b);
    vec3 c1 = texture(u_image, clamp(v_uv + vec2(cvStep.x, 0.0), 0.0, 1.0)).rgb;
    vec3 c2 = texture(u_image, clamp(v_uv - vec2(cvStep.x, 0.0), 0.0, 1.0)).rgb;
    vec3 c3 = texture(u_image, clamp(v_uv + vec2(0.0, cvStep.y), 0.0, 1.0)).rgb;
    vec3 c4 = texture(u_image, clamp(v_uv - vec2(0.0, cvStep.y), 0.0, 1.0)).rgb;
    float darkCv = min(d0c, min(
      min(min(c1.r, c1.g), c1.b),
      min(min(min(c2.r, c2.g), c2.b), min(min(min(c3.r, c3.g), c3.b), min(min(c4.r, c4.g), c4.b)))
    ));
    vec3 airCv = vec3(0.92);
    float tCv = clamp(1.0 - 0.42 * effCv * (darkCv / 0.92), 0.42, 1.0);
    col = clamp((col - airCv) / tCv + airCv, 0.0, 1.0);

    // Dual-scale local micro-contrast anchored in midtones
    float yCv = luma709(col);
    float yBlurCv = 0.25 * (
      sampleLumaQuick(v_uv + vec2(cvStep.x * 1.4, 0.0)) +
      sampleLumaQuick(v_uv - vec2(cvStep.x * 1.4, 0.0)) +
      sampleLumaQuick(v_uv + vec2(0.0, cvStep.y * 1.4)) +
      sampleLumaQuick(v_uv - vec2(0.0, cvStep.y * 1.4))
    );
    float midWeightCv = clamp(4.0 * yCv * (1.0 - yCv), 0.0, 1.0);
    float yOrigCv = sampleLumaQuick(v_uv);
    col = clamp(col + (yOrigCv - yBlurCv) * midWeightCv * effCv * 0.42, 0.0, 1.0);
  }

  // 2e. 8-Channel HSL Color Mixer
  if (u_hasHsl == 1) {
    const float centers[8] = float[8](0.0, 30.0, 60.0, 120.0, 180.0, 240.0, 280.0, 320.0);
    const float radii[8] = float[8](30.0, 30.0, 35.0, 50.0, 45.0, 45.0, 35.0, 40.0);
    vec3 hsv = rgbToHsv(col);
    float chromaGuard = smoothstep(0.03, 0.14, hsv.y);
    float dh = 0.0;
    float ds = 0.0;
    float dl = 0.0;
    for (int i = 0; i < 8; i++) {
      float dist = abs(hsv.x - centers[i]);
      dist = min(dist, 360.0 - dist);
      float w = (1.0 - smoothstep(radii[i] * 0.15, radii[i], dist)) * chromaGuard;
      dh += (u_hsl[i].x / 100.0) * 30.0 * w;
      ds += (u_hsl[i].y / 100.0) * w;
      dl += (u_hsl[i].z / 100.0) * 0.35 * w;
    }
    hsv.x = mod(hsv.x + dh + 360.0, 360.0);
    hsv.y = clamp(hsv.y * max(0.0, 1.0 + ds), 0.0, 1.0);
    hsv.z = clamp(hsv.z * max(0.0, 1.0 + dl), 0.0, 1.0);
    col = hsvToRgb(hsv);
  }

  // 2f. 3-Way Color Grading Wheels (Shadows / Midtones / Highlights)
  if (u_hasGrading == 1) {
    float ly = luma709(col);
    float pivot = 0.5 + (u_gradeBalance / 100.0) * 0.25;
    float spread = 0.16 + (u_gradeBlending / 100.0) * 0.34;
    float wSh = 1.0 - smoothstep(max(0.0, pivot - spread), min(1.0, pivot + spread * 0.35), ly);
    float wHi = smoothstep(max(0.0, pivot - spread * 0.35), min(1.0, pivot + spread), ly);
    float wMid = clamp(1.0 - abs(ly - pivot) / max(spread, 0.15), 0.0, 1.0);
    float endGuard = smoothstep(0.0, 0.06, ly) * (1.0 - smoothstep(0.94, 1.0, ly));

    col += (wSh * endGuard) * (wheelTintRgb(u_gradeShadows.x, u_gradeShadows.y) + vec3((u_gradeShadows.z / 100.0) * 0.16));
    col += (wMid * endGuard) * (wheelTintRgb(u_gradeMidtones.x, u_gradeMidtones.y) + vec3((u_gradeMidtones.z / 100.0) * 0.16));
    col += (wHi * endGuard) * (wheelTintRgb(u_gradeHighlights.x, u_gradeHighlights.y) + vec3((u_gradeHighlights.z / 100.0) * 0.16));
    col = clamp(col, 0.0, 1.0);
  }

  // 2g. Gamut-safe Vibrance & Saturation
  if (abs(u_vibrance) > 1e-3) {
    float vAmt = u_vibrance / 100.0;
    float cmax = max(max(col.r, col.g), col.b);
    float cmin = min(min(col.r, col.g), col.b);
    float sat = clamp(cmax - cmin, 0.0, 1.0);
    float lum = luma709(col);
    float boost = 1.0 + vAmt * (1.0 - sat);
    if (vAmt > 0.0) {
      float hiDiff = cmax - lum;
      float loDiff = lum - cmin;
      float hiCap = hiDiff > 1e-5 ? (1.0 - lum) / hiDiff : boost;
      float loCap = loDiff > 1e-5 ? lum / loDiff : boost;
      boost = max(min(boost, min(hiCap, loCap)), 1.0);
    }
    col = clamp(vec3(lum) + (col - vec3(lum)) * boost, 0.0, 1.0);
  }

  if (abs(u_saturation) > 1e-3) {
    float sFactor = max(0.0, 1.0 + u_saturation / 100.0);
    float lum = luma709(col);
    if (sFactor > 1.0) {
      float cmax = max(max(col.r, col.g), col.b);
      float cmin = min(min(col.r, col.g), col.b);
      float hiDiff = cmax - lum;
      float loDiff = lum - cmin;
      float hiCap = hiDiff > 1e-5 ? (1.0 - lum) / hiDiff : sFactor;
      float loCap = loDiff > 1e-5 ? lum / loDiff : sFactor;
      sFactor = max(min(sFactor, min(hiCap, loCap)), 1.0);
    }
    col = clamp(vec3(lum) + (col - vec3(lum)) * sFactor, 0.0, 1.0);
  }

  // 2h. Up to 4 Selective Local Mask Adjustments
  col = applyLocalMaskAdj(col, texture(u_maskTex0, v_uv).r, u_maskMeta[0], u_maskTone[0], u_maskDetail[0]);
  col = applyLocalMaskAdj(col, texture(u_maskTex1, v_uv).r, u_maskMeta[1], u_maskTone[1], u_maskDetail[1]);
  col = applyLocalMaskAdj(col, texture(u_maskTex2, v_uv).r, u_maskMeta[2], u_maskTone[2], u_maskDetail[2]);
  col = applyLocalMaskAdj(col, texture(u_maskTex3, v_uv).r, u_maskMeta[3], u_maskTone[3], u_maskDetail[3]);

  // 2i. Texture & Clarity Local Contrast
  if (abs(u_texture) > 1e-3 || abs(u_clarity) > 1e-3) {
    float centerY = sampleLumaQuick(v_uv);
    if (abs(u_texture) > 1e-3) {
      vec2 tFine = u_texelSize * 1.25;
      vec2 tMed = u_texelSize * 4.0;
      float fineY = 0.25 * (
        sampleLumaQuick(v_uv + vec2(tFine.x, 0.0)) +
        sampleLumaQuick(v_uv - vec2(tFine.x, 0.0)) +
        sampleLumaQuick(v_uv + vec2(0.0, tFine.y)) +
        sampleLumaQuick(v_uv - vec2(0.0, tFine.y))
      );
      float medY = 0.25 * (
        sampleLumaQuick(v_uv + vec2(tMed.x, tMed.y)) +
        sampleLumaQuick(v_uv + vec2(-tMed.x, tMed.y)) +
        sampleLumaQuick(v_uv + vec2(tMed.x, -tMed.y)) +
        sampleLumaQuick(v_uv + vec2(-tMed.x, -tMed.y))
      );
      col = clamp(col + (fineY - medY) * (u_texture / 100.0) * 0.65, 0.0, 1.0);
    }
    if (abs(u_clarity) > 1e-3) {
      vec2 cStep = u_texelSize * 7.5;
      float wideY = 0.25 * (
        sampleLumaQuick(v_uv + vec2(cStep.x, 0.0)) +
        sampleLumaQuick(v_uv - vec2(cStep.x, 0.0)) +
        sampleLumaQuick(v_uv + vec2(0.0, cStep.y)) +
        sampleLumaQuick(v_uv - vec2(0.0, cStep.y))
      );
      float curY = luma709(col);
      float midW = clamp(4.0 * curY * (1.0 - curY), 0.0, 1.0);
      col = clamp(col + (centerY - wideY) * midW * (u_clarity / 100.0) * 0.50, 0.0, 1.0);
    }
  }

  // 2j. Defringe (Purple / Green Chromatic Aberration Suppression along edges)
  if (u_defringe > 1e-3) {
    float amt = clamp(u_defringe / 100.0, 0.0, 1.0);
    float gx = sampleLumaQuick(v_uv + vec2(u_texelSize.x, 0.0)) - sampleLumaQuick(v_uv - vec2(u_texelSize.x, 0.0));
    float gy = sampleLumaQuick(v_uv + vec2(0.0, u_texelSize.y)) - sampleLumaQuick(v_uv - vec2(0.0, u_texelSize.y));
    float edgeMask = smoothstep(0.06, 0.28, length(vec2(gx, gy)));
    float purpleExcess = max(min(col.r, col.b) - col.g, 0.0);
    float greenExcess = max(col.g - max(col.r, col.b), 0.0);
    float fringe = smoothstep(0.03, 0.22, max(purpleExcess, greenExcess));
    float desat = clamp(edgeMask * fringe * amt, 0.0, 1.0);
    col = mix(col, vec3(luma709(col)), desat);
  }

  // 2k. Shadow-Tapered Unsharp Mask Sharpening + Alt-Drag Mask Preview Mode
  if (u_sharpenAmount > 1e-3 || u_showSharpenMask == 1) {
    float yC = sampleLumaQuick(v_uv);
    float r = clamp(u_sharpenRadius, 0.3, 5.0);
    vec2 sStep = u_texelSize * r;
    float yBlur = (
      sampleLumaQuick(v_uv + vec2(-sStep.x, -sStep.y)) +
      2.0 * sampleLumaQuick(v_uv + vec2(0.0, -sStep.y)) +
      sampleLumaQuick(v_uv + vec2(sStep.x, -sStep.y)) +
      2.0 * sampleLumaQuick(v_uv + vec2(-sStep.x, 0.0)) +
      4.0 * yC +
      2.0 * sampleLumaQuick(v_uv + vec2(sStep.x, 0.0)) +
      sampleLumaQuick(v_uv + vec2(-sStep.x, sStep.y)) +
      2.0 * sampleLumaQuick(v_uv + vec2(0.0, sStep.y)) +
      sampleLumaQuick(v_uv + vec2(sStep.x, sStep.y))
    ) / 16.0;

    float shadowTaper = smoothstep(0.025, 0.16, luma709(col));
    float weight = shadowTaper;
    if (u_sharpenMasking > 1e-3 || u_showSharpenMask == 1) {
      float tl = sampleLumaQuick(v_uv + vec2(-u_texelSize.x, -u_texelSize.y));
      float t  = sampleLumaQuick(v_uv + vec2(0.0, -u_texelSize.y));
      float tr = sampleLumaQuick(v_uv + vec2(u_texelSize.x, -u_texelSize.y));
      float l  = sampleLumaQuick(v_uv + vec2(-u_texelSize.x, 0.0));
      float ri = sampleLumaQuick(v_uv + vec2(u_texelSize.x, 0.0));
      float bl = sampleLumaQuick(v_uv + vec2(-u_texelSize.x, u_texelSize.y));
      float b  = sampleLumaQuick(v_uv + vec2(0.0, u_texelSize.y));
      float br = sampleLumaQuick(v_uv + vec2(u_texelSize.x, u_texelSize.y));
      float sx = (tr + 2.0 * ri + br) - (tl + 2.0 * l + bl);
      float sy = (bl + 2.0 * b + br) - (tl + 2.0 * t + tr);
      float grad = length(vec2(sx, sy)) * 0.25;
      float mThresh = 0.015 + (u_sharpenMasking / 100.0) * 0.18;
      float edgeMask = u_sharpenMasking > 1e-3 ? smoothstep(mThresh * 0.5, mThresh * 1.6, grad) : 1.0;
      weight = shadowTaper * edgeMask;
    }

    if (u_showSharpenMask == 1) {
      fragColor = vec4(vec3(weight), 1.0);
      return;
    }

    float detailScale = 0.65 + (u_sharpenDetail / 100.0) * 0.70;
    float gain = (u_sharpenAmount / 100.0) * 0.95 * detailScale;
    col = clamp(col + (yC - yBlur) * gain * weight, 0.0, 1.0);
  }

  // 2k-bis. DxO-Style Radial Optical Lens Sharpness (Corner-Compensated Micro-Deconvolution)
  if (u_lensSharpness > 1e-3) {
    float ls = clamp(u_lensSharpness / 100.0, 0.0, 1.0);
    float yCenter = sampleLumaQuick(v_uv);
    vec2 lsStep = u_texelSize * 1.15;
    float ySoft = (
      sampleLumaQuick(v_uv + vec2(-lsStep.x, 0.0)) +
      sampleLumaQuick(v_uv + vec2(lsStep.x, 0.0)) +
      sampleLumaQuick(v_uv + vec2(0.0, -lsStep.y)) +
      sampleLumaQuick(v_uv + vec2(0.0, lsStep.y))
    ) * 0.25;
    float detail = yCenter - ySoft;
    // Edge/bokeh mask + shadow noise guard
    float edgeMaskLs = smoothstep(0.008, 0.055, abs(detail));
    float shadowGuardLs = smoothstep(0.03, 0.16, luma709(col));
    vec2 radP = v_uv * 2.0 - 1.0;
    float r2Ls = clamp(dot(radP, radP) * 0.5, 0.0, 1.0);
    float radialBoost = 1.0 + 0.65 * r2Ls;
    col = clamp(col + detail * (ls * 1.35 * radialBoost * edgeMaskLs * shadowGuardLs), 0.0, 1.0);
  }

  // 2l. Elliptical Radial Vignette
  if (abs(u_vignetteAmount) > 1e-3) {
    vec2 p = v_uv * 2.0 - 1.0;
    float dist = length(p);
    float mid = 0.25 + (u_vignetteMidpoint / 100.0) * 0.75;
    float fth = 0.12 + (u_vignetteFeather / 100.0) * 0.65;
    float falloff = smoothstep(max(0.0, mid - fth * 0.4), mid + fth, dist);
    float amt = u_vignetteAmount / 100.0;
    if (amt < 0.0) {
      float gain = max(0.08, 1.0 + amt * 0.85 * falloff);
      col = clamp(col * gain, 0.0, 1.0);
    } else {
      float lift = amt * 0.45 * falloff;
      col = clamp(col + (1.0 - col) * lift, 0.0, 1.0);
    }
  }

  // 2m. Organic Midtone-Weighted Film Grain
  if (u_grainAmount > 1e-3) {
    float scale = max(1.0, 1.0 + (u_grainSize - 20.0) / 35.0);
    vec2 cell = floor(gl_FragCoord.xy / scale);
    float n = (hash12(cell) + hash12(cell + vec2(17.1, 31.7)) - 1.0);
    float rough = 0.6 + (u_grainRoughness / 100.0) * 0.8;
    float ly = luma709(col);
    float midW = clamp(0.25 + 3.0 * ly * (1.0 - ly), 0.0, 1.0);
    col = clamp(col + n * (u_grainAmount / 100.0) * 0.045 * rough * midW, 0.0, 1.0);
  }

  // 2n. Real 32^3 3D LUT via Hardware Trilinear sampler3D
  if (u_useLut == 1 && u_lutStrength > 1e-4) {
    vec3 lutCoord = (clamp(col, 0.0, 1.0) * (u_lutSize - 1.0) + 0.5) / u_lutSize;
    vec3 lutColor = texture(u_lutTex, lutCoord).rgb;
    col = mix(col, lutColor, clamp(u_lutStrength, 0.0, 1.0));
  }

  // 2o. Optional 'J' Highlight / Shadow Clipping Zebra Overlay
  if (u_showClipping == 1) {
    float stripe = step(0.5, fract((gl_FragCoord.x + gl_FragCoord.y) / 8.0));
    float hi = max(max(col.r, col.g), col.b);
    float lo = min(min(col.r, col.g), col.b);
    if (hi >= 0.992) {
      col = mix(vec3(1.0, 0.16, 0.16), vec3(1.0, 0.72, 0.16), stripe);
    } else if (lo <= 0.008) {
      col = mix(vec3(0.12, 0.42, 1.0), vec3(0.06, 0.82, 1.0), stripe);
    }
  }

  fragColor = vec4(col, 1.0);
}
`;

export interface WebGLRenderOptions {
  bypass?: boolean;
  showSharpenMask?: boolean;
  showClipping?: boolean;
}

export function canProbeCanvasContext(canvas: HTMLCanvasElement): boolean {
  if (typeof canvas.getContext !== 'function') return false;
  const isJsdom =
    typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent ?? '');
  if (isJsdom) {
    const fn = canvas.getContext as unknown as { mock?: unknown };
    return Boolean(fn.mock) || typeof WebGL2RenderingContext !== 'undefined';
  }
  return true;
}

export function isWebGL2Supported(): boolean {
  if (typeof document === 'undefined') return false;
  try {
    const canvas = document.createElement('canvas');
    if (!canProbeCanvasContext(canvas)) return false;
    const gl = canvas.getContext('webgl2');
    return gl !== null;
  } catch {
    return false;
  }
}

export class WebGLDarkroomEngine {
  private gl: WebGL2RenderingContext;
  private program: WebGLProgram;
  private vertShader: WebGLShader;
  private fragShader: WebGLShader;
  private vao: WebGLVertexArrayObject | null;
  private vbo: WebGLBuffer | null;
  private imageTex: WebGLTexture | null;
  private lutTex: WebGLTexture | null;
  private maskTexes: Array<WebGLTexture | null>;
  private uniforms: Record<string, WebGLUniformLocation | null> = {};
  private imageWidth = 1;
  private imageHeight = 1;
  private hasLut = false;
  private lutSize = 32;
  private loadedMaskSlots = new Set<number>();
  private disposed = false;

  constructor(gl: WebGL2RenderingContext) {
    this.gl = gl;
    this.vertShader = this.compileShader(gl.VERTEX_SHADER, VERTEX_SHADER_SOURCE);
    this.fragShader = this.compileShader(gl.FRAGMENT_SHADER, FRAGMENT_SHADER_SOURCE);
    this.program = this.linkProgram(this.vertShader, this.fragShader);

    // Fullscreen triangle-strip quad
    this.vao = gl.createVertexArray();
    gl.bindVertexArray(this.vao);
    this.vbo = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, this.vbo);
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
      gl.STATIC_DRAW,
    );
    const posLoc = gl.getAttribLocation(this.program, 'a_pos');
    if (posLoc >= 0) {
      gl.enableVertexAttribArray(posLoc);
      gl.vertexAttribPointer(posLoc, 2, gl.FLOAT, false, 0, 0);
    }
    gl.bindVertexArray(null);

    // Initialize image texture (Unit 0)
    this.imageTex = this.createTexture2D(0, new Uint8Array([0, 0, 0, 255]), 1, 1);

    // Initialize dummy 2x2x2 identity 3D LUT texture (Unit 1) so sampler3D is always valid
    this.lutTex = gl.createTexture();
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_3D, this.lutTex);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_R, gl.CLAMP_TO_EDGE);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    const identity2 = new Uint8Array([
      0, 0, 0, 255, 0, 0, 0, 255, 0, 255, 255, 0,
      0, 0, 255, 255, 0, 255, 0, 255, 255, 255, 255, 255,
    ]);
    gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGB8, 2, 2, 2, 0, gl.RGB, gl.UNSIGNED_BYTE, identity2);

    // Initialize 4 dummy 1x1 black mask textures (Units 2..5)
    this.maskTexes = [];
    for (let i = 0; i < MAX_LOCAL_MASKS; i += 1) {
      this.maskTexes.push(this.createTexture2D(2 + i, new Uint8Array([0, 0, 0, 255]), 1, 1));
    }

    this.cacheUniforms();
  }

  private compileShader(type: number, source: string): WebGLShader {
    const { gl } = this;
    const shader = gl.createShader(type);
    if (!shader) throw new Error('WebGL2 createShader returned null');
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
      const log = gl.getShaderInfoLog(shader) || 'Unknown shader compile error';
      gl.deleteShader(shader);
      throw new Error(`WebGL2 shader compile failed: ${log}`);
    }
    return shader;
  }

  private linkProgram(vs: WebGLShader, fs: WebGLShader): WebGLProgram {
    const { gl } = this;
    const prog = gl.createProgram();
    if (!prog) throw new Error('WebGL2 createProgram returned null');
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(prog) || 'Unknown program link error';
      gl.deleteProgram(prog);
      throw new Error(`WebGL2 program link failed: ${log}`);
    }
    return prog;
  }

  private createTexture2D(unit: number, data: Uint8Array, w: number, h: number): WebGLTexture | null {
    const { gl } = this;
    const tex = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
    return tex;
  }

  private cacheUniforms(): void {
    const { gl, program } = this;
    const names = [
      'u_image',
      'u_lutTex',
      'u_maskTex0',
      'u_maskTex1',
      'u_maskTex2',
      'u_maskTex3',
      'u_texelSize',
      'u_bypass',
      'u_showSharpenMask',
      'u_showClipping',
      'u_exposureEv',
      'u_wbMatrix',
      'u_contrast',
      'u_highlights',
      'u_shadows',
      'u_whites',
      'u_blacks',
      'u_smartLighting',
      'u_clearviewPlus',
      'u_lensSharpness',
      'u_lensCorrection',
      'u_lensVignetting',
      'u_toneCurve',
      'u_hsl',
      'u_hasHsl',
      'u_gradeShadows',
      'u_gradeMidtones',
      'u_gradeHighlights',
      'u_gradeBlending',
      'u_gradeBalance',
      'u_hasGrading',
      'u_vibrance',
      'u_saturation',
      'u_dehaze',
      'u_clarity',
      'u_texture',
      'u_defringe',
      'u_sharpenAmount',
      'u_sharpenRadius',
      'u_sharpenDetail',
      'u_sharpenMasking',
      'u_vignetteAmount',
      'u_vignetteMidpoint',
      'u_vignetteFeather',
      'u_grainAmount',
      'u_grainSize',
      'u_grainRoughness',
      'u_useLut',
      'u_lutSize',
      'u_lutStrength',
      'u_maskMeta',
      'u_maskTone',
      'u_maskDetail',
      'u_spotCount',
      'u_spotPos',
      'u_spotSrc',
    ];
    for (const name of names) {
      this.uniforms[name] = gl.getUniformLocation(program, name);
    }
    gl.useProgram(program);
    gl.uniform1i(this.uniforms.u_image ?? null, 0);
    gl.uniform1i(this.uniforms.u_lutTex ?? null, 1);
    gl.uniform1i(this.uniforms.u_maskTex0 ?? null, 2);
    gl.uniform1i(this.uniforms.u_maskTex1 ?? null, 3);
    gl.uniform1i(this.uniforms.u_maskTex2 ?? null, 4);
    gl.uniform1i(this.uniforms.u_maskTex3 ?? null, 5);
  }

  uploadImage(source: TexImageSource, width: number, height: number): void {
    if (this.disposed) return;
    const { gl } = this;
    this.imageWidth = Math.max(1, width);
    this.imageHeight = Math.max(1, height);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.imageTex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
  }

  uploadLut3D(bytes: Uint8Array, size = 32): void {
    if (this.disposed) return;
    const expected = size * size * size * 3;
    if (bytes.byteLength < expected) return;
    const { gl } = this;
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_3D, this.lutTex);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
    gl.texImage3D(
      gl.TEXTURE_3D,
      0,
      gl.RGB8,
      size,
      size,
      size,
      0,
      gl.RGB,
      gl.UNSIGNED_BYTE,
      bytes,
    );
    this.lutSize = size;
    this.hasLut = true;
  }

  clearLut3D(): void {
    this.hasLut = false;
  }

  uploadMaskTexture(slot: number, source: TexImageSource): void {
    if (this.disposed || slot < 0 || slot >= MAX_LOCAL_MASKS) return;
    const { gl } = this;
    const tex = this.maskTexes[slot];
    if (!tex) return;
    gl.activeTexture(gl.TEXTURE2 + slot);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, 0);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
    this.loadedMaskSlots.add(slot);
  }

  clearMaskSlot(slot: number): void {
    this.loadedMaskSlots.delete(slot);
  }

  render(recipe: ParametricRecipe, options: WebGLRenderOptions = {}): void {
    if (this.disposed) return;
    const { gl, program, uniforms } = this;
    gl.viewport(0, 0, gl.drawingBufferWidth || this.imageWidth, gl.drawingBufferHeight || this.imageHeight);
    gl.useProgram(program);

    gl.uniform2f(uniforms.u_texelSize ?? null, 1 / this.imageWidth, 1 / this.imageHeight);
    gl.uniform1i(uniforms.u_bypass ?? null, options.bypass ? 1 : 0);
    gl.uniform1i(uniforms.u_showSharpenMask ?? null, options.showSharpenMask ? 1 : 0);
    gl.uniform1i(uniforms.u_showClipping ?? null, options.showClipping ? 1 : 0);

    // Linear Tone & White Balance
    gl.uniform1f(uniforms.u_exposureEv ?? null, recipe.exposure_ev ?? 0);
    const wbMat = computeBradfordWbMatrixColMajor(
      recipe.temp_shift ?? 0,
      recipe.tint ?? 0,
      recipe.temperature_k ?? null,
    );
    gl.uniformMatrix3fv(uniforms.u_wbMatrix ?? null, false, wbMat);
    gl.uniform1f(uniforms.u_contrast ?? null, recipe.contrast ?? 0);
    gl.uniform1f(uniforms.u_highlights ?? null, recipe.highlights ?? 0);
    gl.uniform1f(uniforms.u_shadows ?? null, recipe.shadows ?? 0);
    gl.uniform1f(uniforms.u_whites ?? null, recipe.whites ?? 0);
    gl.uniform1f(uniforms.u_blacks ?? null, recipe.blacks ?? 0);
    gl.uniform1f(uniforms.u_smartLighting ?? null, recipe.smart_lighting ?? 0);
    gl.uniform1f(uniforms.u_clearviewPlus ?? null, recipe.clearview_plus ?? 0);
    gl.uniform1f(uniforms.u_lensSharpness ?? null, recipe.lens_sharpness ?? 0);
    gl.uniform1i(uniforms.u_lensCorrection ?? null, recipe.lens_correction ? 1 : 0);
    gl.uniform1f(uniforms.u_lensVignetting ?? null, recipe.lens_vignetting ?? 100);

    // Parametric 4-zone Tone Curve
    const tc = recipe.tone_curve ?? createDefaultToneCurve();
    gl.uniform4f(
      uniforms.u_toneCurve ?? null,
      tc.shadows ?? 0,
      tc.darks ?? 0,
      tc.lights ?? 0,
      tc.highlights ?? 0,
    );

    // 8-channel HSL Color Mixer
    const hsl = recipe.hsl_adjustments ?? createDefaultHsl();
    const hslFlat = new Float32Array(24);
    let hasHsl = false;
    for (let i = 0; i < HSL_CHANNEL_KEYS.length; i += 1) {
      const ch = hsl[HSL_CHANNEL_KEYS[i]!];
      const h = ch?.hue ?? 0;
      const s = ch?.saturation ?? 0;
      const l = ch?.luminance ?? 0;
      hslFlat[i * 3] = h;
      hslFlat[i * 3 + 1] = s;
      hslFlat[i * 3 + 2] = l;
      if (Math.abs(h) > 1e-3 || Math.abs(s) > 1e-3 || Math.abs(l) > 1e-3) {
        hasHsl = true;
      }
    }
    gl.uniform3fv(uniforms.u_hsl ?? null, hslFlat);
    gl.uniform1i(uniforms.u_hasHsl ?? null, hasHsl ? 1 : 0);

    // 3-Way Color Grading Wheels
    const cg = recipe.color_grading ?? createDefaultColorGrading();
    const hasGrading =
      Math.abs(cg.shadows.saturation) > 1e-3 ||
      Math.abs(cg.shadows.luminance) > 1e-3 ||
      Math.abs(cg.midtones.saturation) > 1e-3 ||
      Math.abs(cg.midtones.luminance) > 1e-3 ||
      Math.abs(cg.highlights.saturation) > 1e-3 ||
      Math.abs(cg.highlights.luminance) > 1e-3;
    gl.uniform3f(
      uniforms.u_gradeShadows ?? null,
      cg.shadows.hue,
      cg.shadows.saturation,
      cg.shadows.luminance,
    );
    gl.uniform3f(
      uniforms.u_gradeMidtones ?? null,
      cg.midtones.hue,
      cg.midtones.saturation,
      cg.midtones.luminance,
    );
    gl.uniform3f(
      uniforms.u_gradeHighlights ?? null,
      cg.highlights.hue,
      cg.highlights.saturation,
      cg.highlights.luminance,
    );
    gl.uniform1f(uniforms.u_gradeBlending ?? null, cg.blending ?? 50);
    gl.uniform1f(uniforms.u_gradeBalance ?? null, cg.balance ?? 0);
    gl.uniform1i(uniforms.u_hasGrading ?? null, hasGrading ? 1 : 0);

    // Vibrance, Saturation, Dehaze, Clarity, Texture, Defringe
    gl.uniform1f(uniforms.u_vibrance ?? null, recipe.vibrance ?? 0);
    gl.uniform1f(uniforms.u_saturation ?? null, recipe.saturation ?? 0);
    gl.uniform1f(uniforms.u_dehaze ?? null, recipe.dehaze ?? 0);
    gl.uniform1f(uniforms.u_clarity ?? null, recipe.clarity ?? 0);
    gl.uniform1f(uniforms.u_texture ?? null, recipe.texture ?? 0);
    gl.uniform1f(uniforms.u_defringe ?? null, recipe.defringe ?? 0);

    // Shadow-Tapered Unsharp Mask Sharpening
    gl.uniform1f(uniforms.u_sharpenAmount ?? null, recipe.sharpen_amount ?? 0);
    gl.uniform1f(uniforms.u_sharpenRadius ?? null, recipe.sharpen_radius ?? 1.0);
    gl.uniform1f(uniforms.u_sharpenDetail ?? null, recipe.sharpen_detail ?? 25);
    gl.uniform1f(uniforms.u_sharpenMasking ?? null, recipe.sharpen_masking ?? 20);

    // Vignette & Film Grain
    gl.uniform1f(uniforms.u_vignetteAmount ?? null, recipe.vignette_amount ?? 0);
    gl.uniform1f(uniforms.u_vignetteMidpoint ?? null, recipe.vignette_midpoint ?? 50);
    gl.uniform1f(uniforms.u_vignetteFeather ?? null, recipe.vignette_feather ?? 50);
    gl.uniform1f(uniforms.u_grainAmount ?? null, recipe.grain_amount ?? 0);
    gl.uniform1f(uniforms.u_grainSize ?? null, recipe.grain_size ?? 25);
    gl.uniform1f(uniforms.u_grainRoughness ?? null, recipe.grain_roughness ?? 50);

    // 32^3 3D LUT
    const useLut = Boolean(this.hasLut && recipe.lut_id && (recipe.lut_strength ?? 1) > 1e-4);
    gl.uniform1i(uniforms.u_useLut ?? null, useLut ? 1 : 0);
    gl.uniform1f(uniforms.u_lutSize ?? null, this.lutSize);
    gl.uniform1f(uniforms.u_lutStrength ?? null, recipe.lut_strength ?? 1);

    // Local Selective Masks (up to 4)
    const masks: LocalMaskAdjustment[] = (recipe.masks ?? []).slice(0, MAX_LOCAL_MASKS);
    const maskMeta = new Float32Array(MAX_LOCAL_MASKS * 4);
    const maskTone = new Float32Array(MAX_LOCAL_MASKS * 4);
    const maskDetail = new Float32Array(MAX_LOCAL_MASKS * 4);
    for (let i = 0; i < masks.length; i += 1) {
      const m = masks[i]!;
      const extended = m as LocalMaskAdjustment & {
        highlights?: number;
        shadows?: number;
        clarity?: number;
      };
      const slotReady = this.loadedMaskSlots.has(i) ? 1 : 0;
      maskMeta[i * 4] = slotReady;
      maskMeta[i * 4 + 1] = m.invert ? 1 : 0;
      maskMeta[i * 4 + 2] = m.exposure_ev ?? 0;
      maskMeta[i * 4 + 3] = m.contrast ?? 0;
      maskTone[i * 4] = extended.highlights ?? 0;
      maskTone[i * 4 + 1] = extended.shadows ?? 0;
      maskTone[i * 4 + 2] = m.temp_shift ?? 0;
      maskTone[i * 4 + 3] = m.saturation ?? 0;
      maskDetail[i * 4] = m.vibrance ?? 0;
      maskDetail[i * 4 + 1] = extended.clarity ?? 0;
    }
    gl.uniform4fv(uniforms.u_maskMeta ?? null, maskMeta);
    gl.uniform4fv(uniforms.u_maskTone ?? null, maskTone);
    gl.uniform4fv(uniforms.u_maskDetail ?? null, maskDetail);

    // Spot Heal / Clone Stamp Strokes (up to 16)
    const spots: SpotHealStroke[] = (recipe.spot_heals ?? []).slice(0, MAX_SPOT_HEALS);
    const spotPos = new Float32Array(MAX_SPOT_HEALS * 4);
    const spotSrc = new Float32Array(MAX_SPOT_HEALS * 4);
    for (let i = 0; i < spots.length; i += 1) {
      const s = spots[i]!;
      spotPos[i * 4] = s.x;
      spotPos[i * 4 + 1] = s.y;
      spotPos[i * 4 + 2] = s.radius;
      spotPos[i * 4 + 3] = s.mode === 'clone' ? 1 : 0;
      spotSrc[i * 4] = s.source_x ?? s.x;
      spotSrc[i * 4 + 1] = s.source_y ?? s.y;
      spotSrc[i * 4 + 2] = s.feather ?? 0.5;
      spotSrc[i * 4 + 3] = s.opacity ?? 1.0;
    }
    gl.uniform1i(uniforms.u_spotCount ?? null, spots.length);
    gl.uniform4fv(uniforms.u_spotPos ?? null, spotPos);
    gl.uniform4fv(uniforms.u_spotSrc ?? null, spotSrc);

    // Bind textures explicitly before drawing
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, this.imageTex);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_3D, this.lutTex);
    for (let i = 0; i < MAX_LOCAL_MASKS; i += 1) {
      gl.activeTexture(gl.TEXTURE2 + i);
      gl.bindTexture(gl.TEXTURE_2D, this.maskTexes[i] ?? null);
    }

    gl.bindVertexArray(this.vao);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.bindVertexArray(null);
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    const { gl } = this;
    if (this.imageTex) gl.deleteTexture(this.imageTex);
    if (this.lutTex) gl.deleteTexture(this.lutTex);
    for (const t of this.maskTexes) {
      if (t) gl.deleteTexture(t);
    }
    if (this.vbo) gl.deleteBuffer(this.vbo);
    if (this.vao) gl.deleteVertexArray(this.vao);
    gl.deleteProgram(this.program);
    gl.deleteShader(this.vertShader);
    gl.deleteShader(this.fragShader);
    this.imageTex = null;
    this.lutTex = null;
    this.maskTexes = [];
    this.vbo = null;
    this.vao = null;
    this.loadedMaskSlots.clear();
  }
}

export function createWebGLDarkroomEngine(
  canvas: HTMLCanvasElement,
): WebGLDarkroomEngine | null {
  try {
    if (!canProbeCanvasContext(canvas)) return null;
    const gl = canvas.getContext('webgl2', {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      preserveDrawingBuffer: true,
      powerPreference: 'high-performance',
    });
    if (!gl) return null;
    return new WebGLDarkroomEngine(gl);
  } catch {
    return null;
  }
}
