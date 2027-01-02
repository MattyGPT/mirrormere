import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Aperture,
  Bookmark,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardCopy,
  ClipboardPaste,
  Cloud,
  Columns2,
  Compass,
  Copy,
  Crop,
  Crosshair,
  Download,
  Eraser,
  Eye,
  FileCheck2,
  FileCode2,
  FlipHorizontal2,
  FlipVertical2,
  History,
  ImageDown,
  Layers,
  Loader2,
  Lock,
  Palette,
  Plus,
  Redo2,
  RotateCcw,
  RotateCw,
  Save,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Undo2,
  Unlock,
  Upload,
  Wand2,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { studioApi } from '../api/studio';
import {
  type ActiveCloudJobOut,
  type AiDenoiseStatus,
  type AssetLensOpticsOut,
  type AssetSummary,
  type AssetVariantOut,
  type CloudProvider,
  type ColorWheelGrade,
  type EditPresetOut,
  type EditProposalOut,
  type EditStackOut,
  type ExportLinearDngResponse,
  type LocalMaskAdjustment,
  type LutInfoOut,
  type MaskType,
  type ParametricRecipe,
  type PointClickIn,
  type TasteProfileResponse,
  type VirtualCopyOut,
} from '../api/types';
import type { CloudApprovalLaunch, CloudApprovalResult } from '../components/CloudApprovalModal';
import { ReferenceLookModal } from '../components/ReferenceLookModal';
import {
  formatCloudProvider,
  formatMaskType,
  formatProposalStatus,
  formatProposalTrack,
  formatVariantType,
} from '../utils/labels';
import {
  computeCropBoxForAspect,
  CROP_ASPECT_OPTIONS,
  resolveAspectRatioValue,
} from './CropStraightenOverlay';
import { HistogramAndScopes } from './HistogramAndScopes';
import type { AutoSaveState, EditHistoryEntry } from './HistoryPanel';
import {
  copyRecipeToSession,
  createDefaultColorGrading,
  createDefaultHsl,
  createDefaultToneCurve,
  HSL_CHANNEL_KEYS,
  type HslChannelKey,
  normalizeRecipe,
  readCopiedRecipeFromSession,
} from './recipeUtils';
import type { SampledPreviewPixels } from './WebGLDarkroomCanvas';

const GUIDED_LOOK_CHIPS = [
  'Auto Enhance',
  'Fix Indoor Lighting',
  'Warm Portrait',
  'Moody Cinematic',
  'Bright & Airy',
  'Crisp B&W',
] as const;

const CLEANUP_QUICK_CHIPS = [
  'Remove distractions',
  'Clean background',
  'Soften harsh glare',
  'Subtle relighting',
] as const;

const MASK_TYPE_OPTIONS: Array<{ id: MaskType; label: string }> = [
  { id: 'subject', label: 'Subject' },
  { id: 'background', label: 'Background' },
  { id: 'sky', label: 'Sky' },
  { id: 'depth_foreground', label: 'Foreground' },
  { id: 'depth_background', label: 'Depth Background' },
];

const LOCKABLE_SLIDER_KEYS = new Set<string>([
  'exposure_ev',
  'contrast',
  'temp_shift',
  'tint',
  'vibrance',
  'highlights',
  'shadows',
  'smart_lighting',
  'clearview_plus',
]);

const HSL_SWATCHES: Record<HslChannelKey, { label: string; color: string }> = {
  red: { label: 'Red', color: '#ef4444' },
  orange: { label: 'Orange', color: '#f97316' },
  yellow: { label: 'Yellow', color: '#eab308' },
  green: { label: 'Green', color: '#22c55e' },
  aqua: { label: 'Aqua', color: '#06b6d4' },
  blue: { label: 'Blue', color: '#3b82f6' },
  purple: { label: 'Purple', color: '#a855f7' },
  magenta: { label: 'Magenta', color: '#ec4899' },
};

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

// ============================================================================
// Reusable Calm Collapsible Accordion Section
// ============================================================================

function AccordionSection({
  id,
  title,
  icon,
  badge,
  defaultOpen = false,
  children,
}: {
  id: string;
  title: string;
  icon?: React.ReactNode;
  badge?: React.ReactNode;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section
      data-testid={`accordion-${id}`}
      className="pt-2.5 border-t border-[var(--mm-border)]"
    >
      <button
        type="button"
        data-testid={`accordion-toggle-${id}`}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="w-full flex items-center justify-between gap-2 py-0.5 text-left group"
      >
        <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] group-hover:text-[var(--mm-fg)] transition-colors">
          {open ? (
            <ChevronDown className="w-3.5 h-3.5 shrink-0" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 shrink-0" />
          )}
          {icon}
          <span>{title}</span>
        </div>
        {badge}
      </button>
      {open && <div className="mt-2.5 space-y-2.5">{children}</div>}
    </section>
  );
}

// ============================================================================
// Interactive Circular Color Grading Wheel (Shadows / Midtones / Highlights)
// ============================================================================

function ColorWheelControl({
  label,
  wheelKey,
  grade,
  onChange,
}: {
  label: string;
  wheelKey: 'shadows' | 'midtones' | 'highlights';
  grade: ColorWheelGrade;
  onChange: (next: ColorWheelGrade) => void;
}) {
  const wheelRef = useRef<HTMLDivElement | null>(null);
  const draggingRef = useRef(false);

  const updateFromPointer = (clientX: number, clientY: number) => {
    const el = wheelRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const maxR = Math.max(1, rect.width / 2 - 4);
    const dx = clientX - cx;
    const dy = clientY - cy;
    const dist = Math.min(maxR, Math.hypot(dx, dy));
    const sat = Math.round((dist / maxR) * 100);
    let hue = (Math.atan2(-dy, dx) * 180) / Math.PI;
    if (hue < 0) hue += 360;
    onChange({
      ...grade,
      hue: Math.round(hue),
      saturation: sat,
    });
  };

  const rad = (grade.hue * Math.PI) / 180;
  const rFrac = Math.min(1, Math.max(0, grade.saturation / 100));
  const puckX = 50 + Math.cos(rad) * rFrac * 42;
  const puckY = 50 - Math.sin(rad) * rFrac * 42;

  return (
    <div className="flex flex-col items-center gap-1.5">
      <div className="text-[10px] font-medium text-[var(--mm-fg-muted)]">{label}</div>
      <div
        ref={wheelRef}
        data-testid={`color-wheel-${wheelKey}`}
        role="slider"
        aria-label={`${label} color wheel`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={grade.saturation}
        tabIndex={0}
        onDoubleClick={() => onChange({ hue: 0, saturation: 0, luminance: 0 })}
        onPointerDown={(e) => {
          draggingRef.current = true;
          updateFromPointer(e.clientX, e.clientY);
        }}
        onPointerMove={(e) => {
          if (draggingRef.current) updateFromPointer(e.clientX, e.clientY);
        }}
        onPointerUp={() => {
          draggingRef.current = false;
        }}
        onPointerCancel={() => {
          draggingRef.current = false;
        }}
        title="Drag to tint; double-click to reset"
        style={{
          background:
            'radial-gradient(circle, rgba(24,26,38,0.85) 0%, rgba(24,26,38,0.12) 68%, rgba(24,26,38,0) 100%), conic-gradient(from 90deg, #ff3b30, #ff9500, #ffcc00, #34c759, #00c7be, #007aff, #af52de, #ff2d55, #ff3b30)',
        }}
        className="relative w-[76px] h-[76px] rounded-full border border-[var(--mm-border)] cursor-crosshair select-none shadow-inner"
      >
        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
          <div className="w-1.5 h-1.5 rounded-full bg-white/40" />
        </div>
        <div
          style={{ left: `${puckX}%`, top: `${puckY}%` }}
          className="absolute -translate-x-1/2 -translate-y-1/2 w-3 h-3 rounded-full border-2 border-white bg-[#11121a] shadow pointer-events-none"
        />
      </div>

      {/* Per-Wheel Luminance Slider */}
      <input
        type="range"
        min={-100}
        max={100}
        step={1}
        value={grade.luminance}
        aria-label={`${label} Luminance`}
        data-testid={`color-wheel-${wheelKey}-lum`}
        onChange={(e) => onChange({ ...grade, luminance: Number(e.target.value) })}
        onDoubleClick={() => onChange({ ...grade, luminance: 0 })}
        title={`${label} Luminance (${grade.luminance}) — double-click to reset`}
        className="w-full accent-[var(--mm-accent)]"
      />
      <div className="text-[9px] font-mono-tabular text-[var(--mm-fg-muted)]">
        H {Math.round(grade.hue)}° · S {Math.round(grade.saturation)}
      </div>
    </div>
  );
}

// ============================================================================
// Interactive Parametric 4-Zone Tone Curve SVG Preview
// ============================================================================

function ToneCurveSvg({
  shadows,
  darks,
  lights,
  highlights,
}: {
  shadows: number;
  darks: number;
  lights: number;
  highlights: number;
}) {
  const pathD = useMemo(() => {
    const pts: string[] = [];
    const steps = 48;
    for (let i = 0; i <= steps; i += 1) {
      const x = i / steps;
      const anchor = x * (1 - x) * 4;
      const wSh = Math.exp(-Math.pow((x - 0.14) / 0.14, 2)) * anchor;
      const wDk = Math.exp(-Math.pow((x - 0.36) / 0.18, 2)) * anchor;
      const wLt = Math.exp(-Math.pow((x - 0.64) / 0.18, 2)) * anchor;
      const wHi = Math.exp(-Math.pow((x - 0.86) / 0.14, 2)) * anchor;
      const delta =
        (shadows / 100) * 0.16 * wSh +
        (darks / 100) * 0.16 * wDk +
        (lights / 100) * 0.16 * wLt +
        (highlights / 100) * 0.16 * wHi;
      const y = Math.max(0, Math.min(1, x + delta));
      const sx = (x * 160).toFixed(1);
      const sy = ((1 - y) * 90).toFixed(1);
      pts.push(`${i === 0 ? 'M' : 'L'} ${sx} ${sy}`);
    }
    return pts.join(' ');
  }, [shadows, darks, lights, highlights]);

  return (
    <svg
      viewBox="0 0 160 90"
      data-testid="tone-curve-svg"
      role="img"
      aria-label="Parametric Tone Curve Preview"
      className="w-full h-24 rounded bg-[#090b10] border border-white/10 block"
    >
      <line x1="40" y1="0" x2="40" y2="90" stroke="rgba(255,255,255,0.08)" strokeWidth="1" />
      <line x1="80" y1="0" x2="80" y2="90" stroke="rgba(255,255,255,0.1)" strokeWidth="1" />
      <line x1="120" y1="0" x2="120" y2="90" stroke="rgba(255,255,255,0.08)" strokeWidth="1" />
      <line x1="0" y1="22.5" x2="160" y2="22.5" stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
      <line x1="0" y1="45" x2="160" y2="45" stroke="rgba(255,255,255,0.08)" strokeWidth="1" />
      <line x1="0" y1="67.5" x2="160" y2="67.5" stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
      <line
        x1="0"
        y1="90"
        x2="160"
        y2="0"
        stroke="rgba(255,255,255,0.2)"
        strokeDasharray="3 3"
        strokeWidth="1"
      />
      <path d={pathD} fill="none" stroke="var(--mm-accent)" strokeWidth="2" />
    </svg>
  );
}

// ============================================================================
// DevelopPanel Props & Main Component
// ============================================================================

export interface SpotHealToolConfig {
  active: boolean;
  mode: 'heal' | 'clone';
  radius: number;
  feather: number;
  opacity: number;
  cloneSource: { x: number; y: number } | null;
}

export interface DevelopPanelProps {
  summary: AssetSummary;
  assetAspectRatio: number;
  displayImageUrl: string | null;
  sampledPixels: SampledPreviewPixels | null;
  recipeDraft: ParametricRecipe;
  activeStack: EditStackOut | null;
  autoSaveState: AutoSaveState;
  canUndo: boolean;
  canRedo: boolean;
  savingEdit: boolean;
  editNotice: string | null;
  editError: string | null;
  showClipping: boolean;
  cropModeActive: boolean;
  pointSelectActive: boolean;
  pointSelectPoints: PointClickIn[];
  pointSelectBusy: boolean;
  spotHealTool: SpotHealToolConfig;
  luts: LutInfoOut[];
  uploadingLut: boolean;
  lutError: string | null;
  recommendedLutIds: string[];
  generatingMaskType: MaskType | null;
  maskError: string | null;
  overlayMaskType: string | null;
  tasteProfile: TasteProfileResponse | null;
  lensOptics?: AssetLensOpticsOut | null;
  historyEntries?: EditHistoryEntry[];
  historyCursor?: number;
  onJumpHistory?: (idx: number) => void;
  onOpenHistoryTab?: () => void;
  lockedSliders: string[];
  applyingStyle: boolean;
  tasteExplanation: string | null;
  tasteConfidence: number | null;
  autoDeveloping: boolean;
  autoDevelopReason: string | null;
  tasteError: string | null;
  cloudProvider: CloudProvider;
  activeProposeJob: ActiveCloudJobOut | null;
  activeCleanupJob: ActiveCloudJobOut | null;
  selectedLookChip: string | null;
  guidedLookPrompt: string;
  effectiveGuidedPrompt: string | undefined;
  cleanupPrompt: string;
  proposals: EditProposalOut[];
  variants: AssetVariantOut[];
  activeVariant: AssetVariantOut | null;
  activeCompareMode: 'original' | 'variant' | 'split';
  onUpdateRecipe: (
    updater: (prev: ParametricRecipe) => ParametricRecipe,
    historyLabel?: string,
  ) => void;
  onUndo: () => void;
  onRedo: () => void;
  onSaveEdit: () => void;
  onRevertEdit: () => void;
  onOpenSaveVersion: (preferredLabel?: string) => void;
  canCommitToFile?: boolean;
  hasParametricChanges?: boolean;
  hasOriginalBackup?: boolean;
  originalBackupBytes?: number | null;
  committingToFile?: boolean;
  restoringOriginal?: boolean;
  onCommitToFile?: (keepBackup: boolean) => void;
  onRestoreOriginal?: () => void;
  onOpenXmpExport: () => void;
  onToggleClipping: () => void;
  onToggleCropMode: () => void;
  onSharpenMaskPreviewChange: (active: boolean) => void;
  onTogglePointSelect: () => void;
  onClearPointSelect: () => void;
  onUpdateSpotHealTool: (patch: Partial<SpotHealToolConfig>) => void;
  onUploadLutFile: (e: React.ChangeEvent<HTMLInputElement>) => void;
  onGenerateMask: (maskType: MaskType) => void;
  onToggleOverlayMask: (maskType: string | null) => void;
  onToggleSliderLock: (sliderKey: string) => void;
  onApplyMyStyle: (houseStylePreset?: EditPresetOut | null) => void;
  onAutoDevelopLocal: () => void;
  onSelectLookChip: (chip: string | null) => void;
  onGuidedLookPromptChange: (val: string) => void;
  onCleanupPromptChange: (val: string) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onRecordApprovedCloudJob: (res: CloudApprovalResult) => void;
  onProposalAction: (proposal: EditProposalOut, action: 'accept' | 'reject') => void;
  onSelectVariantMode: (variantId: number, mode: 'original' | 'variant' | 'split') => void;
  onNotify?: (msg: string) => void;
}

export function DevelopPanel({
  summary,
  assetAspectRatio,
  displayImageUrl,
  sampledPixels,
  recipeDraft,
  activeStack,
  autoSaveState,
  canUndo,
  canRedo,
  savingEdit,
  editNotice,
  editError,
  showClipping,
  cropModeActive,
  pointSelectActive,
  pointSelectPoints,
  pointSelectBusy,
  spotHealTool,
  luts,
  uploadingLut,
  lutError,
  recommendedLutIds,
  generatingMaskType,
  maskError,
  overlayMaskType,
  tasteProfile,
  lensOptics = null,
  historyEntries = [],
  historyCursor = 0,
  onJumpHistory,
  onOpenHistoryTab,
  lockedSliders,
  applyingStyle,
  tasteExplanation,
  tasteConfidence,
  autoDeveloping,
  autoDevelopReason,
  tasteError,
  cloudProvider,
  activeProposeJob,
  activeCleanupJob,
  selectedLookChip,
  guidedLookPrompt,
  effectiveGuidedPrompt,
  cleanupPrompt,
  proposals,
  variants,
  activeVariant,
  activeCompareMode,
  onUpdateRecipe,
  onUndo,
  onRedo,
  onSaveEdit,
  onRevertEdit,
  onOpenSaveVersion,
  canCommitToFile = false,
  hasParametricChanges = false,
  hasOriginalBackup = false,
  originalBackupBytes = null,
  committingToFile = false,
  restoringOriginal = false,
  onCommitToFile,
  onRestoreOriginal,
  onOpenXmpExport,
  onToggleClipping,
  onToggleCropMode,
  onSharpenMaskPreviewChange,
  onTogglePointSelect,
  onClearPointSelect,
  onUpdateSpotHealTool,
  onUploadLutFile,
  onGenerateMask,
  onToggleOverlayMask,
  onToggleSliderLock,
  onApplyMyStyle,
  onAutoDevelopLocal,
  onSelectLookChip,
  onGuidedLookPromptChange,
  onCleanupPromptChange,
  onOpenCloudApproval,
  onRecordApprovedCloudJob,
  onProposalAction,
  onSelectVariantMode,
  onNotify,
}: DevelopPanelProps) {
  const lutFileInputRef = useRef<HTMLInputElement | null>(null);
  const providerDisplayName = formatCloudProvider(cloudProvider);

  // Local V5 Darkroom State: AI Denoise, Presets, Virtual Copies, HSL active channel, Auto-Horizon
  const [denoiseStatus, setDenoiseStatus] = useState<AiDenoiseStatus | null>(null);
  const [denoiseBusy, setDenoiseBusy] = useState(false);
  const [denoiseError, setDenoiseError] = useState<string | null>(null);
  const [dngExportBusy, setDngExportBusy] = useState(false);
  const [dngExportResult, setDngExportResult] = useState<ExportLinearDngResponse | null>(null);

  const [presets, setPresets] = useState<EditPresetOut[]>([]);
  const [newPresetName, setNewPresetName] = useState('');
  const [newPresetHouseStyle, setNewPresetHouseStyle] = useState(false);
  const [savingPreset, setSavingPreset] = useState(false);
  const [hasCopiedRecipe, setHasCopiedRecipe] = useState<boolean>(() =>
    Boolean(readCopiedRecipeFromSession()),
  );

  const [virtualCopies, setVirtualCopies] = useState<VirtualCopyOut[]>([]);
  const [newCopyLabel, setNewCopyLabel] = useState('');
  const [virtualCopyBusy, setVirtualCopyBusy] = useState(false);

  const [activeHslChannel, setActiveHslChannel] = useState<HslChannelKey>('red');
  const [autoHorizonBusy, setAutoHorizonBusy] = useState(false);
  const [autoHorizonNote, setAutoHorizonNote] = useState<string | null>(null);
  const [altKeyHeld, setAltKeyHeld] = useState(false);
  const [sharpenMaskToggle, setSharpenMaskToggle] = useState(false);
  const [referenceLookOpen, setReferenceLookOpen] = useState(false);
  const [matchedExtraLuts, setMatchedExtraLuts] = useState<LutInfoOut[]>([]);
  const [commitConfirmOpen, setCommitConfirmOpen] = useState(false);
  const [commitKeepBackup, setCommitKeepBackup] = useState(true);
  const [restoreConfirmOpen, setRestoreConfirmOpen] = useState(false);

  useEffect(() => {
    setCommitConfirmOpen(false);
    setRestoreConfirmOpen(false);
  }, [summary.id]);

  const mergedLuts = useMemo(() => {
    if (matchedExtraLuts.length === 0) return luts;
    const seen = new Set<string>();
    const combined: LutInfoOut[] = [];
    for (const item of [...matchedExtraLuts, ...luts]) {
      if (!seen.has(item.id)) {
        seen.add(item.id);
        combined.push(item);
      }
    }
    return combined;
  }, [luts, matchedExtraLuts]);

  const handleReferenceLookMatched = (lut: LutInfoOut, strength: number) => {
    setMatchedExtraLuts((prev) => [lut, ...prev.filter((item) => item.id !== lut.id)]);
    onUpdateRecipe(
      (r) => ({
        ...r,
        lut_id: lut.id,
        lut_strength: strength,
      }),
      `Matched Look: ${lut.name}`,
    );
    onNotify?.(`Applied reference look "${lut.name}"`);
    void apiClient
      .getLuts()
      .then((res) => {
        if (res?.items && res.items.length > 0) {
          setMatchedExtraLuts((prev) => {
            const byId = new Map<string, LutInfoOut>();
            for (const item of [lut, ...res.items, ...prev]) {
              if (!byId.has(item.id)) byId.set(item.id, item);
            }
            return Array.from(byId.values());
          });
        }
      })
      .catch(() => {});
  };

  // Track global Alt key release so sharpen mask mode never gets stuck
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Alt') setAltKeyHeld(true);
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key === 'Alt') {
        setAltKeyHeld(false);
        if (!sharpenMaskToggle) onSharpenMaskPreviewChange(false);
      }
    };
    const onBlur = () => {
      setAltKeyHeld(false);
      if (!sharpenMaskToggle) onSharpenMaskPreviewChange(false);
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
    };
  }, [sharpenMaskToggle, onSharpenMaskPreviewChange]);

  // Fetch V5 Studio data (Denoise status, Presets, Virtual Copies) when asset changes
  useEffect(() => {
    let cancelled = false;
    setDenoiseError(null);
    setDngExportResult(null);
    setAutoHorizonNote(null);

    studioApi
      .getAiDenoiseStatus(summary.id)
      .then((st) => {
        if (!cancelled) setDenoiseStatus(st);
      })
      .catch(() => {
        if (!cancelled) setDenoiseStatus(null);
      });

    studioApi
      .listEditPresets()
      .then((list) => {
        if (!cancelled) setPresets(Array.isArray(list) ? list : []);
      })
      .catch(() => {
        if (!cancelled) setPresets([]);
      });

    studioApi
      .listVirtualCopies(summary.id)
      .then((list) => {
        if (!cancelled) setVirtualCopies(Array.isArray(list) ? list : []);
      })
      .catch(() => {
        if (!cancelled) setVirtualCopies([]);
      });

    return () => {
      cancelled = true;
    };
  }, [summary.id]);

  // Poll AI Denoise status while queued or running
  const denoisePending =
    denoiseStatus?.status === 'queued' || denoiseStatus?.status === 'running';
  useEffect(() => {
    if (!denoisePending) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      studioApi
        .getAiDenoiseStatus(summary.id)
        .then((st) => {
          if (!cancelled) setDenoiseStatus(st);
        })
        .catch(() => {});
    }, 1800);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [denoisePending, summary.id]);

  const handleRunAiDenoise = async () => {
    setDenoiseBusy(true);
    setDenoiseError(null);
    const amount = recipeDraft.denoise_ai_amount ?? 65;
    try {
      const st = await studioApi.requestAiDenoise(summary.id, {
        amount,
        model_id: recipeDraft.denoise_ai_model ?? null,
        apply_to_stack: true,
      });
      setDenoiseStatus(st);
      onUpdateRecipe(
        (r) => ({
          ...r,
          denoise_ai_amount: amount,
          denoise_ai_model: st.model_id ?? r.denoise_ai_model ?? 'deepprime_default',
        }),
        `AI Denoise ${Math.round(amount)}%`,
      );
      onNotify?.(st.status === 'cached' ? 'AI Denoise applied' : 'AI Denoise queued');
    } catch (err) {
      setDenoiseError(err instanceof Error ? err.message : String(err));
    } finally {
      setDenoiseBusy(false);
    }
  };

  const handleExportLinearDng = async () => {
    setDngExportBusy(true);
    setDenoiseError(null);
    try {
      const res = await studioApi.exportLinearDng(summary.id, {
        amount: recipeDraft.denoise_ai_amount ?? 65,
        model_id: recipeDraft.denoise_ai_model ?? null,
        run_denoise_if_missing: true,
      });
      setDngExportResult(res);
      onNotify?.(`Exported ${res.filename}`);
    } catch (err) {
      setDenoiseError(err instanceof Error ? err.message : String(err));
    } finally {
      setDngExportBusy(false);
    }
  };

  const handleCreatePreset = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newPresetName.trim();
    if (!trimmed || savingPreset) return;
    setSavingPreset(true);
    try {
      const created = await studioApi.createEditPreset({
        name: trimmed,
        category: 'custom',
        recipe: recipeDraft,
        is_house_style: newPresetHouseStyle,
      });
      setPresets((prev) => [
        created,
        ...prev
          .filter((p) => p.id !== created.id)
          .map((p) => (created.is_house_style ? { ...p, is_house_style: false } : p)),
      ]);
      setNewPresetName('');
      setNewPresetHouseStyle(false);
      onNotify?.(
        created.is_house_style
          ? `Saved "${created.name}" as House Style`
          : `Saved preset "${created.name}"`,
      );
    } finally {
      setSavingPreset(false);
    }
  };

  const handlePinDarkroomStyleAsHouseStyle = async () => {
    const recipeToPin = tasteProfile?.median_recipe ?? recipeDraft;
    if (savingPreset) return;
    setSavingPreset(true);
    try {
      const created = await studioApi.createEditPreset({
        name: 'My House Style',
        category: 'house_style',
        recipe: recipeToPin,
        is_house_style: true,
      });
      setPresets((prev) => [
        created,
        ...prev
          .filter((p) => p.id !== created.id)
          .map((p) => ({ ...p, is_house_style: false })),
      ]);
      onNotify?.('Pinned My Darkroom Style as House Style');
    } finally {
      setSavingPreset(false);
    }
  };

  const handleAutoOptics = () => {
    const recSharp = lensOptics?.recommended_sharpness ?? 38;
    const label = lensOptics?.profile_name
      ? `Auto Optics (${lensOptics.profile_name})`
      : 'Auto Optics';
    onUpdateRecipe(
      (r) => ({
        ...r,
        lens_correction: true,
        lens_distortion: 100,
        lens_vignetting: 100,
        lens_ca: true,
        lens_sharpness: recSharp,
      }),
      label,
    );
    onNotify?.(
      lensOptics?.profile_name
        ? `Applied ${lensOptics.profile_name} optics & sharpness`
        : 'Applied optical corrections & lens sharpness',
    );
  };

  const houseStylePreset = useMemo(
    () => presets.find((p) => p.is_house_style) ?? null,
    [presets],
  );

  const handleApplyPreset = (preset: EditPresetOut) => {
    const normalized = normalizeRecipe(preset.recipe);
    const presetHasGeometry =
      normalized.crop_x > 0.0001 ||
      normalized.crop_y > 0.0001 ||
      normalized.crop_w < 0.9999 ||
      normalized.crop_h < 0.9999 ||
      Math.abs(normalized.straighten_deg) > 0.01 ||
      normalized.rotation_90 !== 0 ||
      normalized.flip_h ||
      normalized.flip_v;
    onUpdateRecipe(
      (prev) => ({
        ...normalized,
        ...(presetHasGeometry
          ? {}
          : {
              crop_x: prev.crop_x,
              crop_y: prev.crop_y,
              crop_w: prev.crop_w,
              crop_h: prev.crop_h,
              aspect_ratio: prev.aspect_ratio,
              straighten_deg: prev.straighten_deg,
              rotation_90: prev.rotation_90,
              flip_h: prev.flip_h,
              flip_v: prev.flip_v,
            }),
      }),
      `Applied Preset: ${preset.name}`,
    );
    onNotify?.(`Applied preset "${preset.name}"`);
  };

  const handleCopySettings = () => {
    copyRecipeToSession(recipeDraft);
    setHasCopiedRecipe(true);
    onNotify?.('Copied edit settings');
  };

  const handlePasteSettings = () => {
    const copied = readCopiedRecipeFromSession();
    if (!copied) return;
    onUpdateRecipe(() => copied, 'Pasted Settings');
    onNotify?.('Pasted edit settings');
  };

  const handleAutoHorizonPanel = async () => {
    if (autoHorizonBusy) return;
    setAutoHorizonBusy(true);
    setAutoHorizonNote(null);
    try {
      const res = await studioApi.batchAutoHorizon({
        asset_ids: [summary.id],
        apply: false,
      });
      const item = res.items?.[0];
      if (item && Number.isFinite(item.angle_deg)) {
        const angle = Math.max(-45, Math.min(45, Number(item.angle_deg.toFixed(1))));
        onUpdateRecipe(
          (r) => ({ ...r, straighten_deg: angle }),
          `Auto-Horizon ${angle >= 0 ? '+' : ''}${angle.toFixed(1)}°`,
        );
        setAutoHorizonNote(
          `${angle >= 0 ? '+' : ''}${angle.toFixed(1)}° (${Math.round((item.confidence ?? 0) * 100)}%)`,
        );
      } else {
        setAutoHorizonNote('Already level');
      }
    } catch {
      setAutoHorizonNote('Auto-horizon unavailable');
    } finally {
      setAutoHorizonBusy(false);
    }
  };

  const handleCreateVirtualCopy = async (e: React.FormEvent) => {
    e.preventDefault();
    const label = newCopyLabel.trim();
    if (!label || virtualCopyBusy) return;
    setVirtualCopyBusy(true);
    try {
      const created = await studioApi.createVirtualCopy(summary.id, {
        label,
        recipe: recipeDraft,
        activate: true,
      });
      setVirtualCopies((prev) => [
        created,
        ...prev.map((vc) => ({ ...vc, is_active: false })),
      ]);
      setNewCopyLabel('');
      onNotify?.(`Created virtual copy "${created.label}"`);
    } finally {
      setVirtualCopyBusy(false);
    }
  };

  const handleActivateVirtualCopy = async (copy: VirtualCopyOut) => {
    setVirtualCopyBusy(true);
    try {
      const activated = await studioApi.activateVirtualCopy(summary.id, copy.id);
      setVirtualCopies((prev) =>
        prev.map((vc) => ({ ...vc, is_active: vc.id === activated.id })),
      );
      onUpdateRecipe(
        () => normalizeRecipe(activated.recipe),
        `Virtual Copy: ${activated.label}`,
      );
    } finally {
      setVirtualCopyBusy(false);
    }
  };

  const handleDeleteVirtualCopy = async (copy: VirtualCopyOut) => {
    setVirtualCopyBusy(true);
    try {
      await studioApi.deleteVirtualCopy(summary.id, copy.id);
      setVirtualCopies((prev) => prev.filter((vc) => vc.id !== copy.id));
    } finally {
      setVirtualCopyBusy(false);
    }
  };

  const activeMasks: LocalMaskAdjustment[] = recipeDraft.masks ?? [];
  const toneCurve = recipeDraft.tone_curve ?? createDefaultToneCurve();
  const hsl = recipeDraft.hsl_adjustments ?? createDefaultHsl();
  const colorGrading = recipeDraft.color_grading ?? createDefaultColorGrading();
  const spotHeals = recipeDraft.spot_heals ?? [];

  const updateMaskAdjustment = (maskType: string, patch: Partial<LocalMaskAdjustment>) => {
    onUpdateRecipe((r) => ({
      ...r,
      masks: (r.masks ?? []).map((m) => (m.mask_type === maskType ? { ...m, ...patch } : m)),
    }));
  };

  const removeMaskAdjustment = (maskType: string) => {
    onUpdateRecipe(
      (r) => ({
        ...r,
        masks: (r.masks ?? []).filter((m) => m.mask_type !== maskType),
      }),
      `Removed ${formatMaskType(maskType)} Mask`,
    );
    if (overlayMaskType === maskType) onToggleOverlayMask(null);
  };

  const activeChannelValues = hsl[activeHslChannel];

  return (
    <div className="space-y-3 text-xs">
      {/* Top Bar: Sticky Title, Version, Auto-Save Pill, Undo/Redo, Export XMP */}
      <div className="sticky top-0 z-10 -mx-3 -mt-3 px-3 py-2 bg-[var(--mm-bg-elevated)] border-b border-[var(--mm-border)]/70 flex items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <SlidersHorizontal className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
          <h2 className="text-sm font-semibold truncate">Edit Photo</h2>
          {activeStack && (
            <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
              v{activeStack.version}
            </span>
          )}
          {autoSaveState !== 'idle' && (
            <span
              data-testid="develop-autosave-pill"
              className={`px-1.5 py-0.5 text-[9px] font-medium rounded-full border ${
                autoSaveState === 'saving'
                  ? 'border-[var(--mm-accent)]/50 text-[var(--mm-accent)]'
                  : autoSaveState === 'saved'
                    ? 'border-[var(--mm-success)]/50 text-[var(--mm-success)]'
                    : 'border-[var(--mm-danger)]/50 text-[var(--mm-danger)]'
              }`}
            >
              {autoSaveState === 'saving'
                ? 'Saving…'
                : autoSaveState === 'saved'
                  ? 'Saved'
                  : 'Error'}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            disabled={!canUndo}
            onClick={onUndo}
            title="Undo (Ctrl+Z)"
            aria-label="Undo edit"
            className="p-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-35 mm-radius"
          >
            <Undo2 className="w-3 h-3" />
          </button>
          <button
            type="button"
            disabled={!canRedo}
            onClick={onRedo}
            title="Redo (Ctrl+Shift+Z)"
            aria-label="Redo edit"
            className="p-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-35 mm-radius"
          >
            <Redo2 className="w-3 h-3" />
          </button>
          <button
            type="button"
            onClick={onOpenXmpExport}
            className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <FileCode2 className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>Export .xmp…</span>
          </button>
        </div>
      </div>

      {editNotice && (
        <div className="px-2.5 py-1.5 text-[11px] border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius">
          {editNotice}
        </div>
      )}

      {editError && (
        <div
          role="alert"
          data-testid="loupe-edit-error"
          className="px-2.5 py-1.5 text-[11px] border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
        >
          {editError}
        </div>
      )}

      {/* Live 256-bin RGB + Luminance Histogram & Collapsible Vectorscope */}
      <HistogramAndScopes
        imageUrl={displayImageUrl}
        recipe={recipeDraft}
        sampledPixels={sampledPixels}
        showClipping={showClipping}
        onToggleClipping={onToggleClipping}
      />

      {/* Primary Save New Version + Stack Save / Revert Actions */}
      <div className="space-y-2">
        <button
          type="button"
          data-testid="save-new-version-btn"
          disabled={savingEdit}
          onClick={() => onOpenSaveVersion()}
          className="w-full inline-flex items-center justify-center gap-1.5 py-2 px-3 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius shadow-xs"
        >
          <ImageDown className="w-4 h-4" />
          <span>Save New Version…</span>
        </button>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={savingEdit || committingToFile}
            onClick={onSaveEdit}
            className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 mm-radius"
          >
            <Save className="w-3.5 h-3.5" />
            <span>Save Edit</span>
          </button>
          {onCommitToFile && (
            <button
              type="button"
              data-testid="commit-to-file-btn"
              disabled={
                savingEdit ||
                committingToFile ||
                restoringOriginal ||
                !canCommitToFile ||
                !hasParametricChanges
              }
              onClick={() => {
                setRestoreConfirmOpen(false);
                setCommitConfirmOpen((v) => !v);
              }}
              title={
                !canCommitToFile
                  ? 'Only JPEG, PNG, and WebP files can be overwritten in-place (RAW/HEIC originals are protected)'
                  : !hasParametricChanges
                    ? 'Make an edit first to commit directly onto the file on disk'
                    : `Bake edits directly into ${summary.filename} on disk & reset sliders to 0`
              }
              className="inline-flex items-center gap-1 px-2.5 py-1.5 font-medium border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] hover:bg-[var(--mm-warning)]/20 disabled:opacity-40 mm-radius"
            >
              {committingToFile ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <FileCheck2 className="w-3.5 h-3.5" />
              )}
              <span>{committingToFile ? 'Committing…' : 'Commit to File'}</span>
            </button>
          )}
          <button
            type="button"
            disabled={savingEdit || committingToFile}
            onClick={onRevertEdit}
            className="inline-flex items-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Revert</span>
          </button>
        </div>

        {commitConfirmOpen && onCommitToFile && (
          <div
            data-testid="commit-to-file-confirm"
            className="p-2.5 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/10 mm-radius space-y-2 text-[11px]"
          >
            <div className="text-[var(--mm-fg)] leading-snug">
              Overwrite{' '}
              <code className="font-mono-tabular font-semibold">{summary.filename}</code> on disk
              with your current edits and reset sliders to 0?
            </div>
            <label className="flex items-start gap-1.5 text-[10px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={commitKeepBackup}
                data-testid="commit-keep-backup-checkbox"
                onChange={(e) => setCommitKeepBackup(e.target.checked)}
                className="accent-[var(--mm-accent)] mt-0.5"
              />
              <span>
                Keep hidden safety backup inside Mirrormere (enables 1-click Restore Original)
              </span>
            </label>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                data-testid="confirm-commit-to-file-btn"
                disabled={committingToFile}
                onClick={() => {
                  setCommitConfirmOpen(false);
                  onCommitToFile(commitKeepBackup);
                }}
                className="flex-1 py-1.5 px-2.5 font-semibold bg-[var(--mm-warning)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                Confirm Commit
              </button>
              <button
                type="button"
                onClick={() => setCommitConfirmOpen(false)}
                className="px-2.5 py-1.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {hasOriginalBackup && onRestoreOriginal && (
          <div
            data-testid="restore-original-banner"
            className="p-2 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/80 mm-radius space-y-1.5 text-[11px]"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                Original backup saved
                {originalBackupBytes ? ` (${formatBytes(originalBackupBytes)})` : ''}
              </span>
              {!restoreConfirmOpen ? (
                <button
                  type="button"
                  data-testid="restore-original-btn"
                  disabled={restoringOriginal || committingToFile}
                  onClick={() => {
                    setCommitConfirmOpen(false);
                    setRestoreConfirmOpen(true);
                  }}
                  className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 rounded shrink-0"
                >
                  {restoringOriginal ? (
                    <Loader2 className="w-2.5 h-2.5 animate-spin" />
                  ) : (
                    <RotateCcw className="w-2.5 h-2.5" />
                  )}
                  <span>{restoringOriginal ? 'Restoring…' : 'Restore Original'}</span>
                </button>
              ) : (
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    data-testid="confirm-restore-original-btn"
                    disabled={restoringOriginal}
                    onClick={() => {
                      setRestoreConfirmOpen(false);
                      onRestoreOriginal();
                    }}
                    className="px-2 py-0.5 text-[10px] font-semibold bg-[var(--mm-accent)] text-[#11121a] rounded"
                  >
                    Confirm
                  </button>
                  <button
                    type="button"
                    onClick={() => setRestoreConfirmOpen(false)}
                    className="px-1.5 py-0.5 text-[10px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded"
                  >
                    Cancel
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* 1. AI Noise Reduction (DeepPRIME-class RAW Denoise) */}
      <AccordionSection
        id="ai-denoise"
        title="AI Noise Reduction"
        icon={<Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        badge={
          denoiseStatus && denoiseStatus.status !== 'none' ? (
            <span
              data-testid="denoise-status-badge"
              className={`px-1.5 py-0.5 text-[9px] font-mono-tabular uppercase rounded border ${
                denoiseStatus.status === 'cached'
                  ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                  : denoiseStatus.status === 'failed'
                    ? 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
                    : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
              }`}
            >
              {denoiseStatus.status}
            </span>
          ) : null
        }
      >
        <div className="space-y-2 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <span className="text-[var(--mm-fg-muted)]">
              DeepPRIME-class RAW Denoise
            </span>
            {denoiseStatus?.provider && (
              <span
                data-testid="denoise-provider-badge"
                className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-accent)]"
              >
                {denoiseStatus.provider}
                {denoiseStatus.elapsed_ms != null
                  ? ` · ${Math.round(denoiseStatus.elapsed_ms)}ms`
                  : ''}
              </span>
            )}
          </div>

          <label className="block space-y-0.5">
            <div className="flex justify-between text-[11px]">
              <span
                className="text-[var(--mm-fg-muted)]"
                title="Camera Raw 18.7 semantics: 100% clean chroma always preserved; slider blends luminance grain"
              >
                Luminance Amount
              </span>
              <span className="font-mono-tabular">
                {Math.round(recipeDraft.denoise_ai_amount ?? 65)}%
              </span>
            </div>
            <input
              type="range"
              min={0}
              max={100}
              step={1}
              value={Math.round(recipeDraft.denoise_ai_amount ?? 65)}
              aria-label="AI Denoise Luminance Amount"
              data-testid="denoise-luminance-slider"
              onChange={(e) =>
                onUpdateRecipe((r) => ({
                  ...r,
                  denoise_ai_amount: Number(e.target.value),
                }))
              }
              className="w-full accent-[var(--mm-accent)]"
            />
            <p className="text-[10px] text-[var(--mm-fg-muted)] leading-tight">
              100% clean chroma always preserved; slider blends natural luminance grain.
            </p>
          </label>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="run-ai-denoise-btn"
              disabled={denoiseBusy || denoisePending}
              onClick={() => void handleRunAiDenoise()}
              className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
            >
              {denoiseBusy || denoisePending ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Denoising…</span>
                </>
              ) : (
                <>
                  <Sparkles className="w-3.5 h-3.5" />
                  <span>
                    {denoiseStatus?.status === 'cached' ? 'Re-run AI Denoise' : 'Run AI Denoise'}
                  </span>
                </>
              )}
            </button>

            <button
              type="button"
              data-testid="export-linear-dng-btn"
              disabled={dngExportBusy}
              onClick={() => void handleExportLinearDng()}
              className="inline-flex items-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius"
              title="Export 16-bit Linear DNG from denoised linear pipeline"
            >
              {dngExportBusy ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Download className="w-3 h-3 text-[var(--mm-accent)]" />
              )}
              <span>16-bit DNG</span>
            </button>
          </div>

          {dngExportResult && (
            <div
              data-testid="dng-export-success"
              className="px-2 py-1 text-[10px] border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)] rounded"
            >
              Exported {dngExportResult.filename} ({formatBytes(dngExportResult.byte_size)})
            </div>
          )}

          {denoiseError && (
            <div className="text-[11px] text-[var(--mm-danger)]">{denoiseError}</div>
          )}
        </div>
      </AccordionSection>

      {/* 1b. Optics & Lens Corrections (Sony / Lensfun + DxO-style Radial Lens Sharpness) */}
      <AccordionSection
        id="lens-optics"
        title="Optics & Lens Corrections"
        icon={<Aperture className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        badge={
          recipeDraft.lens_correction || (recipeDraft.lens_sharpness ?? 0) > 0 ? (
            <span
              data-testid="lens-optics-active-badge"
              className="px-1.5 py-0.5 text-[9px] font-mono-tabular uppercase rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
            >
              Active
            </span>
          ) : lensOptics?.matched ? (
            <span
              data-testid="lens-optics-matched-badge"
              className="px-1.5 py-0.5 text-[9px] font-mono-tabular uppercase rounded border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]"
            >
              Profile
            </span>
          ) : null
        }
      >
        <div className="space-y-2.5 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
          <div className="space-y-1">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div
                  data-testid="lens-optics-profile-name"
                  className="text-[11px] font-medium text-[var(--mm-fg)] truncate"
                  title={lensOptics?.profile_name ?? lensOptics?.lens_model ?? 'Generic Optical Profile'}
                >
                  {lensOptics?.profile_name || lensOptics?.lens_model || 'Generic Optical Profile'}
                </div>
                <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] truncate">
                  {[
                    lensOptics?.camera_model,
                    lensOptics?.focal_length_mm != null
                      ? `${Math.round(lensOptics.focal_length_mm)}mm`
                      : null,
                    lensOptics?.aperture != null ? `f/${lensOptics.aperture.toFixed(1)}` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ') || 'No lens EXIF recorded'}
                </div>
              </div>
              {lensOptics && (
                <span className="px-1.5 py-0.5 text-[9px] font-mono-tabular uppercase rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] shrink-0">
                  {lensOptics.source === 'lensfun'
                    ? 'Lensfun'
                    : lensOptics.source === 'builtin'
                      ? 'Calibrated'
                      : 'Generic'}
                </span>
              )}
            </div>
            {lensOptics?.matched && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {lensOptics.has_distortion && (
                  <span className="px-1.5 py-0.5 text-[9px] rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                    Distortion
                  </span>
                )}
                {lensOptics.has_tca && (
                  <span className="px-1.5 py-0.5 text-[9px] rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                    Lateral CA
                  </span>
                )}
                {lensOptics.has_vignetting && (
                  <span className="px-1.5 py-0.5 text-[9px] rounded bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)]">
                    Vignetting
                  </span>
                )}
              </div>
            )}
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="auto-optics-btn"
              onClick={handleAutoOptics}
              className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
            >
              <Aperture className="w-3.5 h-3.5" />
              <span>Auto Optics</span>
            </button>
            {(recipeDraft.lens_correction || (recipeDraft.lens_sharpness ?? 0) > 0) && (
              <button
                type="button"
                data-testid="reset-optics-btn"
                onClick={() =>
                  onUpdateRecipe(
                    (r) => ({
                      ...r,
                      lens_correction: false,
                      lens_sharpness: 0,
                    }),
                    'Disabled Lens Optics',
                  )
                }
                className="px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                Off
              </button>
            )}
          </div>

          <label className="flex items-center justify-between gap-2 text-[11px] cursor-pointer select-none pt-0.5">
            <span className="text-[var(--mm-fg)]">Optical Profile Corrections</span>
            <input
              type="checkbox"
              checked={Boolean(recipeDraft.lens_correction)}
              data-testid="lens-correction-toggle"
              onChange={(e) =>
                onUpdateRecipe((r) => ({ ...r, lens_correction: e.target.checked }))
              }
              className="accent-[var(--mm-accent)]"
            />
          </label>

          {recipeDraft.lens_correction && (
            <div className="space-y-2 pl-2 border-l-2 border-[var(--mm-accent)]/35">
              <label className="block space-y-0.5">
                <div className="flex justify-between text-[11px]">
                  <span className="text-[var(--mm-fg-muted)]">Distortion</span>
                  <span className="font-mono-tabular">
                    {Math.round(recipeDraft.lens_distortion ?? 100)}%
                  </span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={150}
                  step={1}
                  value={Math.round(recipeDraft.lens_distortion ?? 100)}
                  aria-label="Lens Distortion Correction"
                  data-testid="lens-distortion-slider"
                  onChange={(e) =>
                    onUpdateRecipe((r) => ({
                      ...r,
                      lens_distortion: Number(e.target.value),
                    }))
                  }
                  onDoubleClick={() =>
                    onUpdateRecipe((r) => ({ ...r, lens_distortion: 100 }), 'Reset Lens Distortion')
                  }
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="block space-y-0.5">
                <div className="flex justify-between text-[11px]">
                  <span className="text-[var(--mm-fg-muted)]">Optical Vignetting</span>
                  <span className="font-mono-tabular">
                    {Math.round(recipeDraft.lens_vignetting ?? 100)}%
                  </span>
                </div>
                <input
                  type="range"
                  min={0}
                  max={150}
                  step={1}
                  value={Math.round(recipeDraft.lens_vignetting ?? 100)}
                  aria-label="Lens Vignetting Correction"
                  data-testid="lens-vignetting-slider"
                  onChange={(e) =>
                    onUpdateRecipe((r) => ({
                      ...r,
                      lens_vignetting: Number(e.target.value),
                    }))
                  }
                  onDoubleClick={() =>
                    onUpdateRecipe((r) => ({ ...r, lens_vignetting: 100 }), 'Reset Lens Vignetting')
                  }
                  className="w-full accent-[var(--mm-accent)]"
                />
              </label>

              <label className="flex items-center justify-between gap-2 text-[11px] cursor-pointer select-none">
                <span className="text-[var(--mm-fg-muted)]">Lateral Chromatic Aberration (CA)</span>
                <input
                  type="checkbox"
                  checked={recipeDraft.lens_ca ?? true}
                  data-testid="lens-ca-checkbox"
                  onChange={(e) => onUpdateRecipe((r) => ({ ...r, lens_ca: e.target.checked }))}
                  className="accent-[var(--mm-accent)]"
                />
              </label>
            </div>
          )}

          <label className="block space-y-0.5 pt-1 border-t border-[var(--mm-border)]/70">
            <div className="flex items-center justify-between text-[11px]">
              <span
                className="text-[var(--mm-fg-muted)] cursor-pointer select-none hover:text-[var(--mm-fg)]"
                title="DxO-style center-to-corner optical micro-deconvolution with bokeh & shadow noise guard — double-click to reset"
                onDoubleClick={() =>
                  onUpdateRecipe((r) => ({ ...r, lens_sharpness: 0 }), 'Reset Lens Sharpness')
                }
              >
                Lens Sharpness
              </span>
              <span className="font-mono-tabular">
                {Math.round(recipeDraft.lens_sharpness ?? 0)}
                {lensOptics?.recommended_sharpness ? (
                  <span className="text-[10px] text-[var(--mm-fg-muted)] ml-1">
                    (rec {Math.round(lensOptics.recommended_sharpness)})
                  </span>
                ) : null}
              </span>
            </div>
            <input
              type="range"
              min={0}
              max={100}
              step={1}
              value={Math.round(recipeDraft.lens_sharpness ?? 0)}
              aria-label="Lens Sharpness"
              data-testid="lens-sharpness-slider"
              onChange={(e) =>
                onUpdateRecipe((r) => ({
                  ...r,
                  lens_sharpness: Number(e.target.value),
                }))
              }
              onDoubleClick={() =>
                onUpdateRecipe((r) => ({ ...r, lens_sharpness: 0 }), 'Reset Lens Sharpness')
              }
              className="w-full accent-[var(--mm-accent)]"
            />
            <p className="text-[10px] text-[var(--mm-fg-muted)] leading-tight">
              Corner-compensated optical micro-deconvolution with bokeh &amp; shadow protection.
            </p>
          </label>
        </div>
      </AccordionSection>

      {/* 2. Presets & House Style + Copy/Paste Settings */}
      <AccordionSection
        id="presets"
        title="Presets & House Style"
        icon={<Bookmark className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        badge={
          presets.length > 0 ? (
            <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
              {presets.length}
            </span>
          ) : null
        }
      >
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="copy-settings-btn"
            onClick={handleCopySettings}
            className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <ClipboardCopy className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>Copy Settings</span>
          </button>
          <button
            type="button"
            data-testid="paste-settings-btn"
            disabled={!hasCopiedRecipe}
            onClick={handlePasteSettings}
            className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] disabled:opacity-40 mm-radius"
          >
            <ClipboardPaste className="w-3 h-3 text-[var(--mm-accent)]" />
            <span>Paste Settings</span>
          </button>
        </div>

        {presets.length > 0 && (
          <div className="flex flex-wrap gap-1" data-testid="edit-presets-list">
            {presets.map((p) => (
              <button
                key={p.id}
                type="button"
                data-testid={`preset-pill-${p.id}`}
                onClick={() => handleApplyPreset(p)}
                className={`inline-flex items-center gap-1 px-2 py-1 text-[11px] border mm-radius transition-colors ${
                  p.is_house_style
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-medium'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                }`}
              >
                <span>{p.name}</span>
                {p.is_house_style && (
                  <span className="text-[9px] uppercase px-1 rounded bg-[var(--mm-accent)]/20">
                    House
                  </span>
                )}
              </button>
            ))}
          </div>
        )}

        <form onSubmit={(e) => void handleCreatePreset(e)} className="space-y-1.5">
          <div className="flex gap-1.5">
            <input
              type="text"
              value={newPresetName}
              onChange={(e) => setNewPresetName(e.target.value)}
              placeholder="New preset name…"
              aria-label="New preset name"
              data-testid="new-preset-name-input"
              className="flex-1 h-7 px-2 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
            />
            <button
              type="submit"
              disabled={!newPresetName.trim() || savingPreset}
              data-testid="save-preset-btn"
              className="px-2.5 h-7 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
            >
              Save
            </button>
          </div>
          <label className="flex items-center gap-1.5 text-[10px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={newPresetHouseStyle}
              onChange={(e) => setNewPresetHouseStyle(e.target.checked)}
              data-testid="preset-house-style-checkbox"
              className="accent-[var(--mm-accent)]"
            />
            <span>Set as House Style</span>
          </label>
        </form>
      </AccordionSection>

      {/* 2b. Inline Collapsible DxO-Style Edit History */}
      {historyEntries.length > 0 && onJumpHistory && (
        <AccordionSection
          id="inline-history"
          title="Edit History"
          icon={<History className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
          badge={
            <span
              data-testid="inline-history-count"
              className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]"
            >
              {historyCursor + 1}/{historyEntries.length}
            </span>
          }
        >
          <div className="space-y-1.5">
            <div
              data-testid="inline-history-list"
              className="max-h-44 overflow-y-auto space-y-1 pr-0.5"
            >
              {[...historyEntries]
                .map((entry, idx) => ({ entry, idx }))
                .reverse()
                .map(({ entry, idx }) => {
                  const isCurrent = idx === historyCursor;
                  const isFuture = idx > historyCursor;
                  return (
                    <button
                      key={entry.id}
                      type="button"
                      data-testid={`inline-history-step-${idx}`}
                      aria-current={isCurrent ? 'step' : undefined}
                      onClick={() => onJumpHistory(idx)}
                      className={`w-full text-left px-2 py-1 text-[11px] border mm-radius transition-colors flex items-center justify-between gap-2 ${
                        isCurrent
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)] font-medium'
                          : isFuture
                            ? 'border-[var(--mm-border)]/50 bg-[var(--mm-bg)]/40 text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
                            : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      <span className="truncate">{entry.label}</span>
                      <span className="text-[9px] font-mono-tabular text-[var(--mm-fg-muted)] shrink-0">
                        #{idx + 1}
                      </span>
                    </button>
                  );
                })}
            </div>
            {onOpenHistoryTab && (
              <button
                type="button"
                onClick={onOpenHistoryTab}
                className="w-full py-1 text-[10px] text-[var(--mm-accent)] hover:underline text-right"
              >
                Open full History &amp; Snapshots tab →
              </button>
            )}
          </div>
        </AccordionSection>
      )}

      {/* 3. Basic Tone (Open by default) */}
      <AccordionSection id="basic-tone" title="Basic Tone" defaultOpen>
        {/* Personal Taste — Apply My Style & Local Auto Enhance */}
        <div
          data-testid="loupe-apply-my-style"
          className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/8 mm-radius space-y-2"
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
              <Sparkles className="w-3.5 h-3.5" />
              <span>My Darkroom Style</span>
            </div>
            {tasteProfile && (
              <span className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                {tasteProfile.ready
                  ? `${tasteProfile.edit_count} edits`
                  : `${tasteProfile.edit_count}/${tasteProfile.min_edits_recommended} edits`}
              </span>
            )}
          </div>

          <p
            data-testid="taste-profile-summary"
            className="text-[11px] text-[var(--mm-fg-muted)] leading-snug"
          >
            {houseStylePreset
              ? `Pinned House Style: "${houseStylePreset.name}". Apply My Style uses this preset directly.`
              : tasteProfile?.style_summary ||
                'Learns your personal editing style locally from your saved edits.'}
          </p>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="auto-develop-local-btn"
              disabled={autoDeveloping || applyingStyle}
              onClick={onAutoDevelopLocal}
              title="Smart Auto Enhance: face-aware exposure, Smart Lighting, 2-axis WB & ClearView Plus (zero-LLM, local)"
              className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 disabled:opacity-50 mm-radius"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>{autoDeveloping ? 'Analyzing…' : 'Auto Enhance'}</span>
            </button>
            <button
              type="button"
              data-testid="apply-my-style-btn"
              disabled={applyingStyle || autoDeveloping}
              onClick={() => onApplyMyStyle(houseStylePreset)}
              title={
                houseStylePreset
                  ? `Applies your pinned House Style preset ("${houseStylePreset.name}")`
                  : 'Matches your most similar past edits (adaptive fallback when no House Style is pinned)'
              }
              className="flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
            >
              <Wand2 className="w-3.5 h-3.5" />
              <span>{applyingStyle ? 'Applying…' : 'Apply My Style'}</span>
            </button>
            {lockedSliders.length > 0 && (
              <span
                data-testid="locked-sliders-count"
                className="inline-flex items-center gap-1 px-2 py-1 text-[10px] font-mono-tabular border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] rounded shrink-0"
              >
                <Lock className="w-2.5 h-2.5" />
                <span>{lockedSliders.length} locked</span>
              </span>
            )}
          </div>

          <div className="flex items-center justify-between gap-2 pt-0.5 text-[10px] text-[var(--mm-fg-muted)]">
            <span className="truncate">
              House Style:{' '}
              <strong className="text-[var(--mm-fg)]">
                {houseStylePreset
                  ? houseStylePreset.name
                  : tasteProfile?.ready
                    ? 'My Darkroom Style (auto)'
                    : 'Not pinned yet'}
              </strong>
            </span>
            {tasteProfile?.ready && tasteProfile.median_recipe && (
              <button
                type="button"
                data-testid="pin-darkroom-house-style-btn"
                disabled={savingPreset}
                onClick={() => void handlePinDarkroomStyleAsHouseStyle()}
                className="shrink-0 text-[10px] font-medium text-[var(--mm-accent)] hover:underline disabled:opacity-50"
              >
                {houseStylePreset ? 'Update House Style' : 'Set as House Style'}
              </button>
            )}
          </div>

          {autoDevelopReason && (
            <div
              data-testid="auto-develop-reason"
              className="px-2 py-1.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/80 text-[11px] text-[var(--mm-fg)] rounded flex items-center justify-between gap-2"
            >
              <span className="text-[var(--mm-accent)] font-medium">
                Auto Enhance: {autoDevelopReason}
              </span>
              <span className="text-[10px] text-[var(--mm-fg-muted)]">Hold photo for Original</span>
            </div>
          )}

          {tasteExplanation && (
            <div
              data-testid="taste-explanation"
              className="p-2 border border-[var(--mm-success)]/40 bg-[var(--mm-bg)]/80 text-[11px] text-[var(--mm-fg)] rounded space-y-0.5"
            >
              <div className="flex items-center justify-between gap-1 text-[10px] text-[var(--mm-success)] font-medium">
                <span>Applied Your Style</span>
                {tasteConfidence !== null && (
                  <span className="font-mono-tabular">
                    {Math.round(tasteConfidence * 100)}% match
                  </span>
                )}
              </div>
              <p className="leading-snug text-[var(--mm-fg)]">{tasteExplanation}</p>
            </div>
          )}

          {tasteError && <div className="text-[11px] text-[var(--mm-danger)]">{tasteError}</div>}
        </div>

        {/* Light & Color Sliders */}
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Light &amp; Color
            </div>
            <span className="text-[10px] text-[var(--mm-fg-muted)]">
              Lock sliders to keep values
            </span>
          </div>

          {(
            [
              { key: 'exposure_ev', label: 'Exposure', min: -4, max: 4, step: 0.1, unit: ' EV' },
              { key: 'contrast', label: 'Contrast', min: -100, max: 100, step: 1, unit: '' },
              { key: 'highlights', label: 'Highlights', min: -100, max: 100, step: 1, unit: '' },
              { key: 'shadows', label: 'Shadows', min: -100, max: 100, step: 1, unit: '' },
              { key: 'whites', label: 'Whites', min: -100, max: 100, step: 1, unit: '' },
              { key: 'blacks', label: 'Blacks', min: -100, max: 100, step: 1, unit: '' },
              {
                key: 'smart_lighting',
                label: 'Smart Lighting',
                min: 0,
                max: 100,
                step: 1,
                unit: '',
                hint: 'DxO-style local dynamic-range optimizer in linear light',
              },
              {
                key: 'clearview_plus',
                label: 'ClearView Plus',
                min: 0,
                max: 100,
                step: 1,
                unit: '',
                hint: 'Skin-safe atmospheric haze removal & local micro-contrast',
              },
              { key: 'temp_shift', label: 'Temperature', min: -100, max: 100, step: 1, unit: '' },
              { key: 'tint', label: 'Tint', min: -100, max: 100, step: 1, unit: '' },
              { key: 'vibrance', label: 'Vibrance', min: -100, max: 100, step: 1, unit: '' },
              { key: 'saturation', label: 'Saturation', min: -100, max: 100, step: 1, unit: '' },
            ] as ReadonlyArray<{
              key:
                | 'exposure_ev'
                | 'contrast'
                | 'highlights'
                | 'shadows'
                | 'whites'
                | 'blacks'
                | 'smart_lighting'
                | 'clearview_plus'
                | 'temp_shift'
                | 'tint'
                | 'vibrance'
                | 'saturation';
              label: string;
              min: number;
              max: number;
              step: number;
              unit: string;
              hint?: string;
            }>
          ).map((s) => {
            const lockable = LOCKABLE_SLIDER_KEYS.has(s.key);
            const isLocked = lockedSliders.includes(s.key);
            const inputId = `loupe-slider-${s.key}`;
            const curVal = Number(recipeDraft[s.key] ?? 0);
            return (
              <div key={s.key} className="space-y-0.5">
                <div className="flex items-center justify-between text-[11px]">
                  <div className="flex items-center gap-1.5">
                    <label
                      htmlFor={inputId}
                      title={
                        s.hint
                          ? `${s.hint} — double-click to reset to 0`
                          : `Double-click to reset ${s.label} to 0`
                      }
                      onDoubleClick={() =>
                        onUpdateRecipe((r) => ({ ...r, [s.key]: 0 }), `Reset ${s.label}`)
                      }
                      className="text-[var(--mm-fg-muted)] cursor-pointer select-none hover:text-[var(--mm-fg)]"
                    >
                      {s.label}
                    </label>
                    {lockable && (
                      <button
                        type="button"
                        data-testid={`lock-slider-${s.key}`}
                        aria-label={`Lock ${s.label}`}
                        aria-pressed={isLocked}
                        onClick={() => onToggleSliderLock(s.key)}
                        className={`p-0.5 rounded transition-colors ${
                          isLocked
                            ? 'text-[var(--mm-warning)] bg-[var(--mm-warning)]/15'
                            : 'text-[var(--mm-fg-muted)]/60 hover:text-[var(--mm-fg)]'
                        }`}
                      >
                        {isLocked ? (
                          <Lock className="w-3 h-3" />
                        ) : (
                          <Unlock className="w-3 h-3" />
                        )}
                      </button>
                    )}
                  </div>
                  <span className="font-mono-tabular">
                    {s.step < 1 ? curVal.toFixed(1) : curVal}
                    {s.unit}
                  </span>
                </div>
                <input
                  id={inputId}
                  type="range"
                  min={s.min}
                  max={s.max}
                  step={s.step}
                  value={curVal}
                  onChange={(e) =>
                    onUpdateRecipe((r) => ({ ...r, [s.key]: Number(e.target.value) }))
                  }
                  onDoubleClick={() =>
                    onUpdateRecipe((r) => ({ ...r, [s.key]: 0 }), `Reset ${s.label}`)
                  }
                  title={`Double-click to reset ${s.label} to 0`}
                  aria-label={s.label}
                  className="w-full accent-[var(--mm-accent)]"
                />
              </div>
            );
          })}
        </div>
      </AccordionSection>

      {/* 4. Crop & Straighten (Open by default so Straighten slider is immediately accessible) */}
      <AccordionSection
        id="crop"
        title="Crop & Straighten"
        icon={<Crop className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        defaultOpen
      >
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="toggle-crop-overlay-btn"
            aria-pressed={cropModeActive}
            onClick={onToggleCropMode}
            className={`flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 border mm-radius transition-colors ${
              cropModeActive
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-medium'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
            }`}
          >
            <Crop className="w-3.5 h-3.5" />
            <span>{cropModeActive ? 'Editing Crop…' : 'Interactive Crop'}</span>
          </button>

          <button
            type="button"
            data-testid="auto-horizon-btn"
            disabled={autoHorizonBusy}
            onClick={() => void handleAutoHorizonPanel()}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 mm-radius"
          >
            {autoHorizonBusy ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Compass className="w-3.5 h-3.5" />
            )}
            <span>Auto-Horizon</span>
          </button>
        </div>

        {autoHorizonNote && (
          <div
            data-testid="auto-horizon-note"
            className="text-[10px] font-mono-tabular text-[var(--mm-success)]"
          >
            Auto-Horizon: {autoHorizonNote}
          </div>
        )}

        <div className="flex flex-wrap gap-1">
          {CROP_ASPECT_OPTIONS.map((preset) => {
            const active = (recipeDraft.aspect_ratio ?? 'original') === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                data-testid={`crop-aspect-${preset.id}`}
                onClick={() => {
                  const targetRatio = resolveAspectRatioValue(preset.id, assetAspectRatio);
                  const box = computeCropBoxForAspect(targetRatio, assetAspectRatio);
                  onUpdateRecipe(
                    (r) => ({
                      ...r,
                      ...(preset.id === 'free' ? {} : box),
                      aspect_ratio: preset.id === 'original' ? null : preset.id,
                    }),
                    `Crop ${preset.label}`,
                  );
                }}
                className={`px-2 py-0.5 text-[11px] font-mono-tabular border rounded transition-colors ${
                  active
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                    : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]'
                }`}
              >
                {preset.label}
              </button>
            );
          })}
        </div>
        <p className="text-[10px] text-[var(--mm-fg-muted)]">
          Hold <kbd className="px-1 py-0.5 border border-[var(--mm-border)] rounded bg-[var(--mm-bg)] font-mono-tabular">Ctrl</kbd> or <kbd className="px-1 py-0.5 border border-[var(--mm-border)] rounded bg-[var(--mm-bg)] font-mono-tabular">Alt</kbd> while dragging any crop handle to lock Original ratio.
        </p>

        <label className="block space-y-1">
          <div className="flex justify-between text-[11px]">
            <span
              className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
              title="Double-click to reset Straighten to 0°"
              onDoubleClick={() =>
                onUpdateRecipe((r) => ({ ...r, straighten_deg: 0 }), 'Reset Straighten')
              }
            >
              Straighten
            </span>
            <span className="font-mono-tabular">{recipeDraft.straighten_deg.toFixed(1)}°</span>
          </div>
          <input
            type="range"
            min={-45}
            max={45}
            step={0.5}
            value={recipeDraft.straighten_deg}
            onChange={(e) =>
              onUpdateRecipe((r) => ({ ...r, straighten_deg: Number(e.target.value) }))
            }
            onDoubleClick={() =>
              onUpdateRecipe((r) => ({ ...r, straighten_deg: 0 }), 'Reset Straighten')
            }
            title="Double-click to reset to 0°"
            aria-label="Straighten"
            className="w-full accent-[var(--mm-accent)]"
          />
        </label>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() =>
              onUpdateRecipe((r) => ({
                ...r,
                rotation_90: (((r.rotation_90 + 90) % 360) as 0 | 90 | 180 | 270),
              }))
            }
            className="flex-1 inline-flex items-center justify-center gap-1 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <RotateCw className="w-3.5 h-3.5" />
            <span>Rotate 90°</span>
          </button>
          <button
            type="button"
            onClick={() => onUpdateRecipe((r) => ({ ...r, flip_h: !r.flip_h }))}
            className={`px-2.5 py-1 border mm-radius inline-flex items-center gap-1 ${
              recipeDraft.flip_h
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)]'
            }`}
          >
            <FlipHorizontal2 className="w-3.5 h-3.5" />
            <span>H</span>
          </button>
          <button
            type="button"
            onClick={() => onUpdateRecipe((r) => ({ ...r, flip_v: !r.flip_v }))}
            className={`px-2.5 py-1 border mm-radius inline-flex items-center gap-1 ${
              recipeDraft.flip_v
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)]'
            }`}
          >
            <FlipVertical2 className="w-3.5 h-3.5" />
            <span>V</span>
          </button>
        </div>
      </AccordionSection>

      {/* 5. Tone Curve (4-Zone Parametric + SVG Preview) */}
      <AccordionSection id="tone-curve" title="Tone Curve">
        <ToneCurveSvg
          shadows={toneCurve.shadows}
          darks={toneCurve.darks}
          lights={toneCurve.lights}
          highlights={toneCurve.highlights}
        />
        {(
          [
            { key: 'highlights', label: 'Curve Highlights' },
            { key: 'lights', label: 'Curve Lights' },
            { key: 'darks', label: 'Curve Darks' },
            { key: 'shadows', label: 'Curve Shadows' },
          ] as const
        ).map((z) => (
          <label key={z.key} className="block space-y-0.5">
            <div className="flex justify-between text-[11px]">
              <span className="text-[var(--mm-fg-muted)]">{z.label.replace('Curve ', '')}</span>
              <span className="font-mono-tabular">{toneCurve[z.key]}</span>
            </div>
            <input
              type="range"
              min={-100}
              max={100}
              step={1}
              value={toneCurve[z.key]}
              aria-label={z.label}
              onChange={(e) => {
                const val = Number(e.target.value);
                onUpdateRecipe((r) => ({
                  ...r,
                  tone_curve: { ...(r.tone_curve ?? createDefaultToneCurve()), [z.key]: val },
                }));
              }}
              onDoubleClick={() =>
                onUpdateRecipe((r) => ({
                  ...r,
                  tone_curve: { ...(r.tone_curve ?? createDefaultToneCurve()), [z.key]: 0 },
                }))
              }
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        ))}
      </AccordionSection>

      {/* 6. Color Mixer (8-Channel HSL) */}
      <AccordionSection id="hsl" title="Color Mixer (HSL)">
        <div className="grid grid-cols-4 gap-1" data-testid="hsl-swatch-grid">
          {HSL_CHANNEL_KEYS.map((chKey) => {
            const sw = HSL_SWATCHES[chKey];
            const vals = hsl[chKey];
            const modified =
              Math.abs(vals.hue) > 0 || Math.abs(vals.saturation) > 0 || Math.abs(vals.luminance) > 0;
            const active = activeHslChannel === chKey;
            return (
              <button
                key={chKey}
                type="button"
                data-testid={`hsl-swatch-${chKey}`}
                aria-pressed={active}
                onClick={() => setActiveHslChannel(chKey)}
                className={`inline-flex items-center justify-center gap-1 px-1.5 py-1 text-[10px] border rounded transition-colors ${
                  active
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)] font-medium'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: sw.color }}
                />
                <span className="truncate">{sw.label}</span>
                {modified && <span className="w-1 h-1 rounded-full bg-[var(--mm-accent)]" />}
              </button>
            );
          })}
        </div>

        {(
          [
            { key: 'hue', label: 'Hue' },
            { key: 'saturation', label: 'Saturation' },
            { key: 'luminance', label: 'Luminance' },
          ] as const
        ).map((prop) => (
          <label key={prop.key} className="block space-y-0.5">
            <div className="flex justify-between text-[11px]">
              <span className="text-[var(--mm-fg-muted)]">
                {HSL_SWATCHES[activeHslChannel].label} {prop.label}
              </span>
              <span className="font-mono-tabular">{activeChannelValues[prop.key]}</span>
            </div>
            <input
              type="range"
              min={-100}
              max={100}
              step={1}
              value={activeChannelValues[prop.key]}
              aria-label={`HSL ${HSL_SWATCHES[activeHslChannel].label} ${prop.label}`}
              onChange={(e) => {
                const val = Number(e.target.value);
                onUpdateRecipe((r) => {
                  const base = r.hsl_adjustments ?? createDefaultHsl();
                  return {
                    ...r,
                    hsl_adjustments: {
                      ...base,
                      [activeHslChannel]: { ...base[activeHslChannel], [prop.key]: val },
                    },
                  };
                });
              }}
              onDoubleClick={() =>
                onUpdateRecipe((r) => {
                  const base = r.hsl_adjustments ?? createDefaultHsl();
                  return {
                    ...r,
                    hsl_adjustments: {
                      ...base,
                      [activeHslChannel]: { ...base[activeHslChannel], [prop.key]: 0 },
                    },
                  };
                })
              }
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        ))}
      </AccordionSection>

      {/* 7. Color Grading (3-Way Wheels) */}
      <AccordionSection id="color-grading" title="Color Grading (3-Way)">
        <div className="grid grid-cols-3 gap-2">
          <ColorWheelControl
            label="Shadows"
            wheelKey="shadows"
            grade={colorGrading.shadows}
            onChange={(next) =>
              onUpdateRecipe((r) => ({
                ...r,
                color_grading: { ...(r.color_grading ?? createDefaultColorGrading()), shadows: next },
              }))
            }
          />
          <ColorWheelControl
            label="Midtones"
            wheelKey="midtones"
            grade={colorGrading.midtones}
            onChange={(next) =>
              onUpdateRecipe((r) => ({
                ...r,
                color_grading: { ...(r.color_grading ?? createDefaultColorGrading()), midtones: next },
              }))
            }
          />
          <ColorWheelControl
            label="Highlights"
            wheelKey="highlights"
            grade={colorGrading.highlights}
            onChange={(next) =>
              onUpdateRecipe((r) => ({
                ...r,
                color_grading: { ...(r.color_grading ?? createDefaultColorGrading()), highlights: next },
              }))
            }
          />
        </div>
        <div className="grid grid-cols-2 gap-2">
          <label className="block space-y-0.5">
            <div className="flex justify-between text-[10px]">
              <span className="text-[var(--mm-fg-muted)]">Blending</span>
              <span className="font-mono-tabular">{colorGrading.blending}</span>
            </div>
            <input
              type="range"
              min={0}
              max={100}
              step={1}
              value={colorGrading.blending}
              aria-label="Color Grading Blending"
              onChange={(e) =>
                onUpdateRecipe((r) => ({
                  ...r,
                  color_grading: {
                    ...(r.color_grading ?? createDefaultColorGrading()),
                    blending: Number(e.target.value),
                  },
                }))
              }
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
          <label className="block space-y-0.5">
            <div className="flex justify-between text-[10px]">
              <span className="text-[var(--mm-fg-muted)]">Balance</span>
              <span className="font-mono-tabular">{colorGrading.balance}</span>
            </div>
            <input
              type="range"
              min={-100}
              max={100}
              step={1}
              value={colorGrading.balance}
              aria-label="Color Grading Balance"
              onChange={(e) =>
                onUpdateRecipe((r) => ({
                  ...r,
                  color_grading: {
                    ...(r.color_grading ?? createDefaultColorGrading()),
                    balance: Number(e.target.value),
                  },
                }))
              }
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        </div>
      </AccordionSection>

      {/* 8. Detail & Optics (Dehaze, Texture, Clarity, Shadow-Tapered Sharpening + Alt-Drag Masking, Defringe) */}
      <AccordionSection id="detail" title="Detail & Optics">
        {(
          [
            { key: 'dehaze', label: 'Dehaze', min: -100, max: 100, step: 1 },
            { key: 'texture', label: 'Texture', min: -100, max: 100, step: 1 },
            { key: 'clarity', label: 'Clarity', min: -100, max: 100, step: 1 },
            { key: 'defringe', label: 'Defringe', min: 0, max: 100, step: 1 },
          ] as const
        ).map((s) => (
          <label key={s.key} className="block space-y-0.5">
            <div className="flex justify-between text-[11px]">
              <span className="text-[var(--mm-fg-muted)]">{s.label}</span>
              <span className="font-mono-tabular">{recipeDraft[s.key] ?? 0}</span>
            </div>
            <input
              type="range"
              min={s.min}
              max={s.max}
              step={s.step}
              value={recipeDraft[s.key] ?? 0}
              aria-label={s.label}
              onChange={(e) =>
                onUpdateRecipe((r) => ({ ...r, [s.key]: Number(e.target.value) }))
              }
              onDoubleClick={() => onUpdateRecipe((r) => ({ ...r, [s.key]: 0 }))}
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        ))}

        {/* Shadow-Tapered Unsharp Mask Sharpening with Alt-Drag Live Mask Preview */}
        <div className="p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2">
          <div className="flex items-center justify-between gap-1">
            <span className="text-[10px] uppercase tracking-wider font-semibold text-[var(--mm-fg-muted)]">
              Sharpening
            </span>
            <button
              type="button"
              data-testid="toggle-sharpen-mask-preview"
              aria-pressed={sharpenMaskToggle || altKeyHeld}
              onClick={() => {
                const next = !sharpenMaskToggle;
                setSharpenMaskToggle(next);
                onSharpenMaskPreviewChange(next);
              }}
              title="Preview grayscale sharpening edge mask (or hold Alt while dragging Masking)"
              className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] border rounded ${
                sharpenMaskToggle
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Eye className="w-3 h-3" />
              <span>Mask View</span>
            </button>
          </div>

          {(
            [
              { key: 'sharpen_amount', label: 'Sharpen Amount', min: 0, max: 150, step: 1, def: 0 },
              { key: 'sharpen_radius', label: 'Sharpen Radius', min: 0.5, max: 3.0, step: 0.1, def: 1.0 },
              { key: 'sharpen_detail', label: 'Sharpen Detail', min: 0, max: 100, step: 1, def: 25 },
              { key: 'sharpen_masking', label: 'Sharpen Masking', min: 0, max: 100, step: 1, def: 20 },
            ] as const
          ).map((s) => (
            <label key={s.key} className="block space-y-0.5">
              <div className="flex justify-between text-[11px]">
                <span className="text-[var(--mm-fg-muted)]">{s.label.replace('Sharpen ', '')}</span>
                <span className="font-mono-tabular">
                  {s.step < 1
                    ? Number(recipeDraft[s.key] ?? s.def).toFixed(1)
                    : recipeDraft[s.key] ?? s.def}
                </span>
              </div>
              <input
                type="range"
                min={s.min}
                max={s.max}
                step={s.step}
                value={recipeDraft[s.key] ?? s.def}
                aria-label={s.label}
                data-testid={`slider-${s.key}`}
                onPointerDown={(e) => {
                  if (e.altKey || altKeyHeld) onSharpenMaskPreviewChange(true);
                }}
                onPointerMove={(e) => {
                  if (e.buttons > 0) {
                    onSharpenMaskPreviewChange(Boolean(e.altKey || altKeyHeld || sharpenMaskToggle));
                  }
                }}
                onPointerUp={() => {
                  if (!sharpenMaskToggle) onSharpenMaskPreviewChange(false);
                }}
                onPointerCancel={() => {
                  if (!sharpenMaskToggle) onSharpenMaskPreviewChange(false);
                }}
                onChange={(e) =>
                  onUpdateRecipe((r) => ({ ...r, [s.key]: Number(e.target.value) }))
                }
                onDoubleClick={() => onUpdateRecipe((r) => ({ ...r, [s.key]: s.def }))}
                className="w-full accent-[var(--mm-accent)]"
              />
            </label>
          ))}
          <p className="text-[10px] text-[var(--mm-fg-muted)]">
            Hold <kbd className="px-1 py-0.2 rounded border border-[var(--mm-border)]">Alt</kbd> while dragging Sharpening / Masking to preview edge mask.
          </p>
        </div>
      </AccordionSection>

      {/* 9. Effects (Vignette & Film Grain) */}
      <AccordionSection id="effects" title="Effects">
        {(
          [
            { key: 'vignette_amount', label: 'Vignette Amount', min: -100, max: 100, step: 1, def: 0 },
            { key: 'vignette_midpoint', label: 'Vignette Midpoint', min: 0, max: 100, step: 1, def: 50 },
            { key: 'vignette_feather', label: 'Vignette Feather', min: 0, max: 100, step: 1, def: 50 },
            { key: 'grain_amount', label: 'Grain Amount', min: 0, max: 100, step: 1, def: 0 },
            { key: 'grain_size', label: 'Grain Size', min: 0, max: 100, step: 1, def: 25 },
            { key: 'grain_roughness', label: 'Grain Roughness', min: 0, max: 100, step: 1, def: 50 },
          ] as const
        ).map((s) => (
          <label key={s.key} className="block space-y-0.5">
            <div className="flex justify-between text-[11px]">
              <span className="text-[var(--mm-fg-muted)]">{s.label}</span>
              <span className="font-mono-tabular">{recipeDraft[s.key] ?? s.def}</span>
            </div>
            <input
              type="range"
              min={s.min}
              max={s.max}
              step={s.step}
              value={recipeDraft[s.key] ?? s.def}
              aria-label={s.label}
              onChange={(e) =>
                onUpdateRecipe((r) => ({ ...r, [s.key]: Number(e.target.value) }))
              }
              onDoubleClick={() => onUpdateRecipe((r) => ({ ...r, [s.key]: s.def }))}
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        ))}
      </AccordionSection>

      {/* 10. Film Looks (32^3 3D LUTs) */}
      <AccordionSection
        id="film-looks"
        title="Film Looks"
        icon={<Palette className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        defaultOpen
      >
        <div data-testid="loupe-film-looks" className="space-y-2.5">
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <button
              type="button"
              data-testid="match-reference-photo-btn"
              onClick={() => setReferenceLookOpen(true)}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
            >
              <Sparkles className="w-3 h-3" />
              <span>Match Reference Photo…</span>
            </button>
            <button
              type="button"
              disabled={uploadingLut}
              onClick={() => lutFileInputRef.current?.click()}
              className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
            >
              <Upload className="w-3 h-3 text-[var(--mm-accent)]" />
              <span>{uploadingLut ? 'Importing…' : 'Import .cube Look'}</span>
            </button>
            <input
              ref={lutFileInputRef}
              type="file"
              accept=".cube"
              aria-label="Import .cube Look file"
              onChange={onUploadLutFile}
              className="hidden"
            />
          </div>

          {lutError && <div className="text-[11px] text-[var(--mm-danger)]">{lutError}</div>}

          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              data-testid="lut-card-none"
              aria-pressed={!recipeDraft.lut_id}
              onClick={() => onUpdateRecipe((r) => ({ ...r, lut_id: null }), 'Cleared Film Look')}
              className={`p-2 text-left border mm-radius transition-colors space-y-1.5 ${
                !recipeDraft.lut_id
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <div className="h-2.5 w-full rounded-sm border border-[var(--mm-border)] bg-gradient-to-r from-[#24283b] via-[#565f89] to-[#c0caf5]" />
              <div className="text-[11px] font-medium truncate">None</div>
            </button>

            {(recommendedLutIds.length > 0
              ? [...mergedLuts].sort((a, b) => {
                  const ia = recommendedLutIds.indexOf(a.id);
                  const ib = recommendedLutIds.indexOf(b.id);
                  if (ia === -1 && ib === -1) return 0;
                  if (ia === -1) return 1;
                  if (ib === -1) return -1;
                  return ia - ib;
                })
              : mergedLuts
            ).map((lut) => {
              const active = recipeDraft.lut_id === lut.id;
              const isTopRecommended = recommendedLutIds[0] === lut.id;
              const swatches =
                lut.preview_swatches && lut.preview_swatches.length > 0
                  ? lut.preview_swatches
                  : ['#3b4261', '#7aa2f7', '#e0af68'];
              return (
                <button
                  key={lut.id}
                  type="button"
                  data-testid={`lut-card-${lut.id}`}
                  aria-pressed={active}
                  title={lut.description || lut.name}
                  onClick={() =>
                    onUpdateRecipe(
                      (r) => ({
                        ...r,
                        lut_id: lut.id,
                        lut_strength: r.lut_strength ?? 1,
                      }),
                      `Look: ${lut.name}`,
                    )
                  }
                  className={`p-2 text-left border mm-radius transition-colors space-y-1.5 ${
                    active
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)] ring-1 ring-[var(--mm-accent)]/50'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-fg-muted)]'
                  }`}
                >
                  <div className="flex h-2.5 w-full overflow-hidden rounded-sm border border-white/10">
                    {swatches.map((hex, i) => (
                      <span
                        key={`${lut.id}-${hex}-${i}`}
                        className="flex-1 h-full"
                        style={{ backgroundColor: hex }}
                      />
                    ))}
                  </div>
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[11px] font-medium truncate text-[var(--mm-fg)]">
                      {lut.name}
                    </span>
                    {isTopRecommended && (
                      <span className="px-1 py-0.2 text-[9px] font-semibold uppercase rounded bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] shrink-0">
                        Fit
                      </span>
                    )}
                  </div>
                </button>
              );
            })}
          </div>

          {recipeDraft.lut_id && (
            <label className="block space-y-0.5 pt-1">
              <div className="flex justify-between text-[11px]">
                <span
                  className="text-[var(--mm-fg-muted)] cursor-pointer select-none"
                  onDoubleClick={() => onUpdateRecipe((r) => ({ ...r, lut_strength: 1 }))}
                >
                  Look Strength
                </span>
                <span className="font-mono-tabular">
                  {Math.round((recipeDraft.lut_strength ?? 1) * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={100}
                step={1}
                value={Math.round((recipeDraft.lut_strength ?? 1) * 100)}
                onChange={(e) =>
                  onUpdateRecipe((r) => ({
                    ...r,
                    lut_strength: Number(e.target.value) / 100,
                  }))
                }
                onDoubleClick={() => onUpdateRecipe((r) => ({ ...r, lut_strength: 1 }))}
                aria-label="Look Strength"
                className="w-full accent-[var(--mm-accent)]"
              />
            </label>
          )}
        </div>
      </AccordionSection>

      {/* 11. Masks & Local Adjustments (with Interactive Click-to-Mask Point Select) */}
      <AccordionSection
        id="masks"
        title="Masks & Local Adjustments"
        icon={<Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        defaultOpen
      >
        <div data-testid="loupe-selective-masks" className="space-y-2.5">
          {/* Interactive Click-to-Mask Point Select Toggle */}
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="mask-point-select-toggle"
              aria-pressed={pointSelectActive}
              onClick={onTogglePointSelect}
              className={`flex-1 inline-flex items-center justify-center gap-1.5 py-1.5 px-2 border mm-radius transition-colors ${
                pointSelectActive
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                  : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20'
              }`}
            >
              {pointSelectBusy ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Crosshair className="w-3.5 h-3.5" />
              )}
              <span>{pointSelectActive ? 'Click Photo to Mask…' : 'Click to Mask'}</span>
            </button>
            {pointSelectPoints.length > 0 && (
              <button
                type="button"
                data-testid="mask-point-select-clear"
                onClick={onClearPointSelect}
                className="px-2 py-1.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] mm-radius"
              >
                Clear ({pointSelectPoints.length})
              </button>
            )}
          </div>
          {pointSelectActive && (
            <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
              Click to add foreground point; Shift+click or right-click to exclude background.
            </p>
          )}

          <div className="flex flex-wrap gap-1">
            {MASK_TYPE_OPTIONS.map((opt) => {
              const hasActive = activeMasks.some((m) => m.mask_type === opt.id);
              const isBusy = generatingMaskType === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  disabled={generatingMaskType !== null}
                  data-testid={`mask-create-${opt.id}`}
                  onClick={() => onGenerateMask(opt.id)}
                  className={`px-2 py-1 text-[11px] border mm-radius transition-colors disabled:opacity-50 ${
                    hasActive
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] font-medium'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                  }`}
                >
                  {isBusy ? `${opt.label}…` : opt.label}
                </button>
              );
            })}
          </div>

          {maskError && <div className="text-[11px] text-[var(--mm-danger)]">{maskError}</div>}

          {activeMasks.length > 0 && (
            <div className="space-y-2.5">
              {activeMasks.map((mask) => {
                const label = formatMaskType(mask.mask_type);
                const overlayOn = overlayMaskType === mask.mask_type;
                return (
                  <div
                    key={mask.mask_type}
                    data-testid={`active-mask-${mask.mask_type}`}
                    className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2"
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="text-[11px] font-semibold text-[var(--mm-fg)]">
                        {label} Mask
                      </span>
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          aria-pressed={overlayOn}
                          onClick={() => onToggleOverlayMask(overlayOn ? null : mask.mask_type)}
                          title="Toggle translucent ruby mask overlay"
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] border rounded transition-colors ${
                            overlayOn
                              ? 'border-rose-500/70 bg-rose-500/20 text-rose-300'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                          }`}
                        >
                          <Eye className="w-3 h-3" />
                          <span>Overlay</span>
                        </button>
                        <button
                          type="button"
                          aria-pressed={mask.invert}
                          aria-label={`Invert ${label} mask`}
                          onClick={() =>
                            updateMaskAdjustment(mask.mask_type, { invert: !mask.invert })
                          }
                          className={`px-1.5 py-0.5 text-[10px] border rounded transition-colors ${
                            mask.invert
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                          }`}
                        >
                          Invert
                        </button>
                        <button
                          type="button"
                          aria-label={`Remove ${label} mask`}
                          onClick={() => removeMaskAdjustment(mask.mask_type)}
                          className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </div>

                    <div className="space-y-1.5">
                      <label className="block space-y-0.5">
                        <div className="flex justify-between text-[10px]">
                          <span className="text-[var(--mm-fg-muted)]">Exposure</span>
                          <span className="font-mono-tabular">
                            {mask.exposure_ev.toFixed(1)} EV
                          </span>
                        </div>
                        <input
                          type="range"
                          min={-2}
                          max={2}
                          step={0.1}
                          value={mask.exposure_ev}
                          onChange={(e) =>
                            updateMaskAdjustment(mask.mask_type, {
                              exposure_ev: Number(e.target.value),
                            })
                          }
                          onDoubleClick={() =>
                            updateMaskAdjustment(mask.mask_type, { exposure_ev: 0 })
                          }
                          aria-label={`${label} Exposure`}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>

                      <label className="block space-y-0.5">
                        <div className="flex justify-between text-[10px]">
                          <span className="text-[var(--mm-fg-muted)]">Contrast</span>
                          <span className="font-mono-tabular">{mask.contrast}</span>
                        </div>
                        <input
                          type="range"
                          min={-100}
                          max={100}
                          step={1}
                          value={mask.contrast}
                          onChange={(e) =>
                            updateMaskAdjustment(mask.mask_type, {
                              contrast: Number(e.target.value),
                            })
                          }
                          onDoubleClick={() =>
                            updateMaskAdjustment(mask.mask_type, { contrast: 0 })
                          }
                          aria-label={`${label} Contrast`}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>

                      <label className="block space-y-0.5">
                        <div className="flex justify-between text-[10px]">
                          <span className="text-[var(--mm-fg-muted)]">Warmth</span>
                          <span className="font-mono-tabular">{mask.temp_shift}</span>
                        </div>
                        <input
                          type="range"
                          min={-100}
                          max={100}
                          step={1}
                          value={mask.temp_shift}
                          onChange={(e) =>
                            updateMaskAdjustment(mask.mask_type, {
                              temp_shift: Number(e.target.value),
                            })
                          }
                          onDoubleClick={() =>
                            updateMaskAdjustment(mask.mask_type, { temp_shift: 0 })
                          }
                          aria-label={`${label} Warmth`}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>

                      <label className="block space-y-0.5">
                        <div className="flex justify-between text-[10px]">
                          <span className="text-[var(--mm-fg-muted)]">Vibrance</span>
                          <span className="font-mono-tabular">{mask.vibrance}</span>
                        </div>
                        <input
                          type="range"
                          min={-100}
                          max={100}
                          step={1}
                          value={mask.vibrance}
                          onChange={(e) =>
                            updateMaskAdjustment(mask.mask_type, {
                              vibrance: Number(e.target.value),
                            })
                          }
                          onDoubleClick={() =>
                            updateMaskAdjustment(mask.mask_type, { vibrance: 0 })
                          }
                          aria-label={`${label} Vibrance`}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>

                      <label className="block space-y-0.5">
                        <div className="flex justify-between text-[10px]">
                          <span className="text-[var(--mm-fg-muted)]">Saturation</span>
                          <span className="font-mono-tabular">{mask.saturation ?? 0}</span>
                        </div>
                        <input
                          type="range"
                          min={-100}
                          max={100}
                          step={1}
                          value={mask.saturation ?? 0}
                          onChange={(e) =>
                            updateMaskAdjustment(mask.mask_type, {
                              saturation: Number(e.target.value),
                            })
                          }
                          onDoubleClick={() =>
                            updateMaskAdjustment(mask.mask_type, { saturation: 0 })
                          }
                          aria-label={`${label} Saturation`}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </AccordionSection>

      {/* 12. Spot Heal / Clone Stamp */}
      <AccordionSection
        id="spot-heal"
        title="Spot Heal / Clone Stamp"
        icon={<Eraser className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        badge={
          spotHeals.length > 0 ? (
            <span className="font-mono-tabular text-[10px] text-[var(--mm-accent)]">
              {spotHeals.length}
            </span>
          ) : null
        }
      >
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            data-testid="spot-heal-toggle-btn"
            aria-pressed={spotHealTool.active}
            onClick={() => onUpdateSpotHealTool({ active: !spotHealTool.active })}
            className={`flex-1 py-1.5 px-2 border mm-radius font-medium transition-colors ${
              spotHealTool.active
                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a]'
                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
            }`}
          >
            {spotHealTool.active ? 'Brush Active (Click Photo)' : 'Activate Spot Brush'}
          </button>
          <div className="flex border border-[var(--mm-border)] mm-radius overflow-hidden">
            {(['heal', 'clone'] as const).map((m) => (
              <button
                key={m}
                type="button"
                data-testid={`spot-mode-${m}`}
                onClick={() => onUpdateSpotHealTool({ mode: m, active: true })}
                className={`px-2 py-1 text-[10px] uppercase ${
                  spotHealTool.mode === m
                    ? 'bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-semibold'
                    : 'bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                }`}
              >
                {m}
              </button>
            ))}
          </div>
        </div>

        {spotHealTool.mode === 'clone' && (
          <p className="text-[10px] text-[var(--mm-fg-muted)]">
            {spotHealTool.cloneSource
              ? `Clone source locked (${Math.round(spotHealTool.cloneSource.x * 100)}%, ${Math.round(spotHealTool.cloneSource.y * 100)}%). Alt+click photo to move.`
              : 'Alt+click on the photo to sample a Clone Stamp source point.'}
          </p>
        )}

        <label className="block space-y-0.5">
          <div className="flex justify-between text-[10px]">
            <span className="text-[var(--mm-fg-muted)]">Brush Size</span>
            <span className="font-mono-tabular">{Math.round(spotHealTool.radius * 1000)} px</span>
          </div>
          <input
            type="range"
            min={0.006}
            max={0.12}
            step={0.002}
            value={spotHealTool.radius}
            aria-label="Spot Brush Size"
            onChange={(e) => onUpdateSpotHealTool({ radius: Number(e.target.value) })}
            className="w-full accent-[var(--mm-accent)]"
          />
        </label>

        <div className="grid grid-cols-2 gap-2">
          <label className="block space-y-0.5">
            <div className="flex justify-between text-[10px]">
              <span className="text-[var(--mm-fg-muted)]">Feather</span>
              <span className="font-mono-tabular">{Math.round(spotHealTool.feather * 100)}%</span>
            </div>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={spotHealTool.feather}
              aria-label="Spot Brush Feather"
              onChange={(e) => onUpdateSpotHealTool({ feather: Number(e.target.value) })}
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
          <label className="block space-y-0.5">
            <div className="flex justify-between text-[10px]">
              <span className="text-[var(--mm-fg-muted)]">Opacity</span>
              <span className="font-mono-tabular">{Math.round(spotHealTool.opacity * 100)}%</span>
            </div>
            <input
              type="range"
              min={0.1}
              max={1}
              step={0.05}
              value={spotHealTool.opacity}
              aria-label="Spot Brush Opacity"
              onChange={(e) => onUpdateSpotHealTool({ opacity: Number(e.target.value) })}
              className="w-full accent-[var(--mm-accent)]"
            />
          </label>
        </div>

        {spotHeals.length > 0 && (
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              data-testid="spot-heal-undo-btn"
              onClick={() =>
                onUpdateRecipe(
                  (r) => ({ ...r, spot_heals: (r.spot_heals ?? []).slice(0, -1) }),
                  'Undo Spot Stroke',
                )
              }
              className="flex-1 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              Undo Last ({spotHeals.length})
            </button>
            <button
              type="button"
              data-testid="spot-heal-clear-btn"
              onClick={() =>
                onUpdateRecipe((r) => ({ ...r, spot_heals: [] }), 'Cleared Spot Strokes')
              }
              className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-danger)] bg-[var(--mm-bg)] mm-radius"
            >
              Clear All
            </button>
          </div>
        )}
      </AccordionSection>

      {/* 13. Virtual Copies */}
      <AccordionSection
        id="virtual-copies"
        title="Virtual Copies"
        icon={<Copy className="w-3.5 h-3.5 text-[var(--mm-accent)]" />}
        badge={
          virtualCopies.length > 0 ? (
            <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
              {virtualCopies.length}
            </span>
          ) : null
        }
      >
        <form onSubmit={(e) => void handleCreateVirtualCopy(e)} className="flex gap-1.5">
          <input
            type="text"
            value={newCopyLabel}
            onChange={(e) => setNewCopyLabel(e.target.value)}
            placeholder="e.g. B&W Print, Warm Film…"
            aria-label="Virtual copy label"
            data-testid="virtual-copy-label-input"
            className="flex-1 h-7 px-2 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
          />
          <button
            type="submit"
            disabled={!newCopyLabel.trim() || virtualCopyBusy}
            data-testid="virtual-copy-create-btn"
            className="inline-flex items-center gap-1 px-2 h-7 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
          >
            <Plus className="w-3 h-3" />
            <span>Create</span>
          </button>
        </form>

        {virtualCopies.length > 0 ? (
          <div className="space-y-1" data-testid="virtual-copies-list">
            {virtualCopies.map((vc) => (
              <div
                key={vc.id}
                data-testid={`virtual-copy-${vc.id}`}
                className={`flex items-center justify-between gap-1.5 px-2 py-1.5 border mm-radius ${
                  vc.is_active
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/70'
                }`}
              >
                <button
                  type="button"
                  disabled={virtualCopyBusy}
                  onClick={() => void handleActivateVirtualCopy(vc)}
                  className="flex-1 text-left flex items-center gap-1.5 min-w-0"
                >
                  {vc.is_active && (
                    <Check className="w-3 h-3 text-[var(--mm-accent)] shrink-0" />
                  )}
                  <span className="truncate font-medium">{vc.label}</span>
                </button>
                <button
                  type="button"
                  disabled={virtualCopyBusy}
                  aria-label={`Delete virtual copy ${vc.label}`}
                  onClick={() => void handleDeleteVirtualCopy(vc)}
                  className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                >
                  <Trash2 className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-[10px] text-[var(--mm-fg-muted)]">
            Store alternate looks (&ldquo;B&W Print&rdquo;, &ldquo;Warm Film&rdquo;) with zero extra disk files.
          </p>
        )}
      </AccordionSection>

      {/* 14. Opt-In Cloud AI Tools & Returned Proposals */}
      {onOpenCloudApproval && (
        <section className="space-y-3 pt-3 border-t border-[var(--mm-border)]">
          <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
            <Cloud className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>Cloud AI Tools (Opt-In)</span>
          </div>

          {activeProposeJob && (
            <div
              data-testid="cloud-propose-active-banner"
              role="status"
              className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-fg)] mm-radius space-y-1"
            >
              <div className="flex items-start gap-2">
                <span className="mt-1 w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse shrink-0" />
                <span className="text-[11px] leading-snug">
                  {formatCloudProvider(activeProposeJob.provider || cloudProvider)} is analyzing
                  this photo and will return with edit suggestions shortly…
                </span>
              </div>
              {activeProposeJob.instruction_prompt && (
                <div className="pl-4 text-[10px] text-[var(--mm-fg-muted)] truncate">
                  Direction: &ldquo;{activeProposeJob.instruction_prompt}&rdquo;
                </div>
              )}
            </div>
          )}

          <div
            data-testid="guided-look-section"
            className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[10px] uppercase tracking-wider font-semibold text-[var(--mm-fg-muted)]">
                Guided Look (Optional)
              </span>
              {(selectedLookChip || guidedLookPrompt.trim()) && !activeProposeJob && (
                <button
                  type="button"
                  onClick={() => {
                    onSelectLookChip(null);
                    onGuidedLookPromptChange('');
                  }}
                  className="text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                >
                  Clear
                </button>
              )}
            </div>

            <div className="flex flex-wrap gap-1">
              {GUIDED_LOOK_CHIPS.map((chip) => {
                const active = selectedLookChip === chip;
                const chipSlug = chip.toLowerCase().replace(/[^a-z0-9]+/g, '-');
                return (
                  <button
                    key={chip}
                    type="button"
                    disabled={Boolean(activeProposeJob)}
                    aria-pressed={active}
                    data-testid={`guided-look-chip-${chipSlug}`}
                    onClick={() => onSelectLookChip(active ? null : chip)}
                    className={`px-2 py-0.5 text-[10px] border rounded transition-colors disabled:opacity-45 ${
                      active
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                    }`}
                  >
                    {chip}
                  </button>
                );
              })}
            </div>

            <input
              type="text"
              value={guidedLookPrompt}
              disabled={Boolean(activeProposeJob)}
              onChange={(e) => onGuidedLookPromptChange(e.target.value)}
              placeholder="Optional: ask for a look (e.g. warmer skin tones, lift shadows, tighter crop)"
              aria-label="Guided look prompt"
              data-testid="guided-look-input"
              className="w-full h-7 px-2 text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none disabled:opacity-50 mm-radius"
            />

            <button
              type="button"
              data-testid="suggest-edits-btn"
              disabled={Boolean(activeProposeJob)}
              onClick={() =>
                onOpenCloudApproval({
                  operationType: 'cloud_edit_propose',
                  assets: [summary],
                  provider: cloudProvider,
                  instructionPrompt: effectiveGuidedPrompt,
                  instruction: effectiveGuidedPrompt,
                  onCompleted: onRecordApprovedCloudJob,
                })
              }
              className="w-full inline-flex items-center justify-center gap-1.5 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 disabled:cursor-not-allowed font-medium mm-radius"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>
                {activeProposeJob
                  ? 'Analyzing photo…'
                  : `Suggest Edits with ${providerDisplayName}`}
              </span>
            </button>
          </div>

          {activeCleanupJob && (
            <div
              data-testid="cloud-cleanup-active-banner"
              role="status"
              className="p-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-fg)] mm-radius space-y-1"
            >
              <div className="flex items-start gap-2">
                <span className="mt-1 w-2 h-2 rounded-full bg-[var(--mm-accent)] animate-pulse shrink-0" />
                <span className="text-[11px] leading-snug">
                  Nano Banana 3 is creating your edited version…
                </span>
              </div>
              {activeCleanupJob.instruction_prompt && (
                <div className="pl-4 text-[10px] text-[var(--mm-fg-muted)] truncate">
                  Prompt: &ldquo;{activeCleanupJob.instruction_prompt}&rdquo;
                </div>
              )}
            </div>
          )}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!cleanupPrompt.trim() || activeCleanupJob) return;
              const prompt = cleanupPrompt.trim();
              onOpenCloudApproval({
                operationType: 'cloud_cleanup_nano',
                assets: [summary],
                instructionPrompt: prompt,
                instruction: prompt,
                onCompleted: onRecordApprovedCloudJob,
              });
            }}
            className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2"
          >
            <label className="text-[11px] font-medium text-[var(--mm-fg)] block">
              Generative Edit / Cleanup (Nano Banana 3)
            </label>
            <div className="flex flex-wrap gap-1">
              {CLEANUP_QUICK_CHIPS.map((chip) => {
                const active = cleanupPrompt.trim().toLowerCase() === chip.toLowerCase();
                const chipSlug = chip.toLowerCase().replace(/[^a-z0-9]+/g, '-');
                return (
                  <button
                    key={chip}
                    type="button"
                    disabled={Boolean(activeCleanupJob)}
                    aria-pressed={active}
                    data-testid={`cleanup-chip-${chipSlug}`}
                    onClick={() => onCleanupPromptChange(active ? '' : chip)}
                    className={`px-2 py-0.5 text-[10px] border rounded transition-colors disabled:opacity-45 ${
                      active
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] font-medium'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                    }`}
                  >
                    {chip}
                  </button>
                );
              })}
            </div>
            <div className="flex gap-1.5">
              <input
                type="text"
                value={cleanupPrompt}
                disabled={Boolean(activeCleanupJob)}
                onChange={(e) => onCleanupPromptChange(e.target.value)}
                placeholder="Describe an edit or distraction to remove…"
                aria-label="Generative edit or distraction cleanup instruction"
                data-testid="cleanup-prompt-input"
                className="flex-1 h-7 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none disabled:opacity-50 mm-radius"
              />
              <button
                type="submit"
                data-testid="cleanup-submit-btn"
                disabled={!cleanupPrompt.trim() || Boolean(activeCleanupJob)}
                className="inline-flex items-center gap-1 px-2.5 h-7 bg-[var(--mm-accent)] text-[#11121a] font-medium disabled:opacity-40 mm-radius shrink-0"
              >
                <Wand2 className="w-3 h-3" />
                <span>{activeCleanupJob ? 'Creating…' : 'Edit'}</span>
              </button>
            </div>
          </form>

          {proposals.length > 0 && (
            <div className="space-y-2">
              <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                Suggestions ({proposals.length})
              </div>
              {proposals.map((prop) => (
                <div
                  key={prop.id}
                  className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2"
                >
                  <div className="flex items-center justify-between text-[10px]">
                    <span className="text-[var(--mm-accent)] font-medium">
                      {prop.title || formatProposalTrack(prop.track)}
                    </span>
                    <span className="text-[var(--mm-fg-muted)]">
                      {formatProposalStatus(prop.status)}
                    </span>
                  </div>
                  {prop.rationale && (
                    <p className="text-[11px] leading-snug text-[var(--mm-fg)]">{prop.rationale}</p>
                  )}
                  {prop.cleanup_instruction && (
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Target: {prop.cleanup_instruction}
                    </p>
                  )}
                  {prop.status === 'proposed' && (
                    <div className="flex items-center gap-1.5">
                      {prop.track === 'generative_cleanup' ? (
                        <button
                          type="button"
                          disabled={Boolean(activeCleanupJob)}
                          onClick={() => {
                            const inst = prop.cleanup_instruction ?? prop.rationale ?? '';
                            onOpenCloudApproval({
                              operationType: 'cloud_cleanup_nano',
                              assets: [summary],
                              instructionPrompt: inst,
                              instruction: inst,
                              proposalId: prop.id,
                              onCompleted: onRecordApprovedCloudJob,
                            });
                          }}
                          className="flex-1 py-1 bg-[var(--mm-accent)] text-[#11121a] font-medium disabled:opacity-45 rounded"
                        >
                          {activeCleanupJob
                            ? 'Creating edited version…'
                            : 'Run AI Distraction Cleanup'}
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => onProposalAction(prop, 'accept')}
                          className="flex-1 py-1 bg-[var(--mm-success)] text-[#11121a] font-medium rounded"
                        >
                          Apply Edit
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => onProposalAction(prop, 'reject')}
                        className="px-2 py-1 border border-[var(--mm-border)] text-[var(--mm-fg-muted)] rounded"
                      >
                        Dismiss
                      </button>
                    </div>
                  )}
                  {prop.status === 'accepted' && prop.track === 'parametric' && (
                    <div className="pt-1 flex items-center justify-end">
                      <button
                        type="button"
                        data-testid={`proposal-save-version-${prop.id}`}
                        onClick={() => onOpenSaveVersion(prop.title ?? undefined)}
                        className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 rounded"
                      >
                        <ImageDown className="w-3 h-3" />
                        <span>Save New Version…</span>
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 15. Saved Versions Strip */}
      {variants.length > 0 && (
        <section
          data-testid="saved-versions-list"
          className="space-y-2 pt-3 border-t border-[var(--mm-border)]"
        >
          <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
            <Layers className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>Saved Versions ({variants.length})</span>
          </div>

          <div className="space-y-1.5">
            {variants.map((v) => {
              const isSelected = activeVariant?.id === v.id;
              const isViewing = isSelected && activeCompareMode === 'variant';
              const isComparing = isSelected && activeCompareMode === 'split';
              const isRendered = v.variant_type === 'rendered_export';
              const badgeLabel = formatVariantType(v.variant_type);
              const versionTitle = v.prompt_text || v.instruction_prompt || badgeLabel;

              return (
                <div
                  key={v.id}
                  data-testid={`saved-version-${v.id}`}
                  className={`p-2 border mm-radius space-y-1.5 transition-colors ${
                    isSelected && activeCompareMode !== 'original'
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/10'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/65'
                  }`}
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <span
                        className={`px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider rounded border ${
                          isRendered
                            ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                            : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                        }`}
                      >
                        {badgeLabel}
                      </span>
                      <span
                        className="text-[11px] font-medium text-[var(--mm-fg)] truncate"
                        title={versionTitle}
                      >
                        {versionTitle}
                      </span>
                    </div>
                    <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                      {v.width && v.height ? `${v.width} × ${v.height}` : 'Full resolution'}
                      {v.byte_size ? ` · ${formatBytes(v.byte_size)}` : ''}
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => onSelectVariantMode(v.id, isViewing ? 'original' : 'variant')}
                      className={`px-2 py-0.5 text-[10px] border rounded transition-colors ${
                        isViewing
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-medium'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      {isViewing ? 'Viewing' : 'View'}
                    </button>
                    <button
                      type="button"
                      onClick={() => onSelectVariantMode(v.id, isComparing ? 'original' : 'split')}
                      className={`inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border rounded transition-colors ${
                        isComparing
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] font-medium'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-accent)]'
                      }`}
                    >
                      <Columns2 className="w-2.5 h-2.5" />
                      <span>Compare (\)</span>
                    </button>
                    <a
                      href={apiClient.getVariantDownloadUrl(v.id)}
                      download
                      data-testid={`download-variant-${v.id}`}
                      className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 text-[10px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] rounded"
                    >
                      <Download className="w-2.5 h-2.5 text-[var(--mm-accent)]" />
                      <span>Download</span>
                    </a>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <ReferenceLookModal
        open={referenceLookOpen}
        sourceAsset={summary}
        onClose={() => setReferenceLookOpen(false)}
        onLookMatched={handleReferenceLookMatched}
      />
    </div>
  );
}
