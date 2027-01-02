import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Cloud,
  DollarSign,
  Info,
  KeyRound,
  RefreshCw,
  ScanFace,
  ShieldCheck,
  Sparkles,
  WifiOff,
  X,
  Zap,
} from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import type {
  AssetFlag,
  AssetSummary,
  CloudApprovalOut,
  CloudEstimateResponse,
  CloudModelOption,
  CloudOperationType,
  CloudOutputResolution,
  CloudProvider,
  LikenessReferenceOut,
} from '../api/types';
import {
  filterVisionModels,
  formatCloudModelOptionLabel,
  getCachedCloudModels,
  resolveProviderTierPresets,
  setCachedCloudModels,
} from '../utils/cloudModels';
import {
  formatCloudModelName,
  formatCloudProvider,
  formatCloudStatus,
} from '../utils/labels';

export interface CloudApprovalResult extends CloudApprovalOut {
  operation_type: CloudOperationType;
  asset_ids: number[];
  base_asset_id?: number | null;
  output_resolution?: CloudOutputResolution;
  instruction_prompt?: string | null;
}

export interface BestShotLaunchContext {
  source?: 'loupe' | 'inbox' | 'timeline' | 'folders' | 'duplicates';
  handlesBestShotReview?: boolean;
  onStageOthersForTrash?: (otherAssetIds: number[], winnerAssetId: number) => void;
  onAssetsPatched?: (assetIds: number[], patch: { flag?: AssetFlag }) => void;
}

export interface CloudApprovalLaunch {
  operationType: CloudOperationType;
  assets: AssetSummary[];
  provider?: CloudProvider;
  batchLimit?: number;
  allRemaining?: boolean;
  yearFilter?: number | null;
  collectionId?: number | null;
  baseAssetId?: number;
  burstGroupId?: number;
  bookId?: number;
  pseudonymizePeople?: boolean;
  attachLikenessRefs?: boolean;
  instruction?: string;
  instructionPrompt?: string;
  proposalId?: number;
  syncExecute?: boolean;
  initialOutputResolution?: CloudOutputResolution;
  bestShotContext?: BestShotLaunchContext;
  onCompleted?: (approval: CloudApprovalResult) => void;
}

interface CloudApprovalModalProps {
  launch: CloudApprovalLaunch | null;
  defaultAttachLikenessRefs?: boolean;
  defaultCloudProvider?: CloudProvider;
  defaultTagProvider?: CloudProvider;
  defaultReasoningProvider?: CloudProvider;
  geminiConfigured?: boolean;
  openAiCompatConfigured?: boolean;
  anthropicConfigured?: boolean;
  defaultReasoningModel?: string;
  defaultTagModel?: string;
  openAiCompatModel?: string;
  openAiCompatReasoningModel?: string;
  anthropicModel?: string;
  anthropicReasoningModel?: string;
  initialOutputResolution?: CloudOutputResolution;
  availableYears?: number[];
  onClose: () => void;
  onApproved?: (approval: CloudApprovalResult) => void;
}

const REASONING_MODELS = ['gemini-4-neon', 'gemini-4-carbon', 'gemini-3.8-flash'];
const TAG_MODELS = ['gemini-3.8-flash', 'gemini-4-neon', 'gemini-4-carbon'];
const IMAGE_MODELS = ['gemini-nano-banana-3', 'gemini-3-pro-image'];
const BATCH_SIZE_OPTIONS = [100, 500, 2500, 5000, 10000] as const;
const CUSTOM_MODEL_OPTION = '__custom_model__';
const CUSTOM_MODEL_DEBOUNCE_MS = 250;

const PROVIDER_SWITCHABLE_OPS = new Set<CloudOperationType>([
  'cloud_vlm_tag',
  'cloud_burst_score',
  'cloud_edit_propose',
  'cloud_book_curate',
  'cloud_ask',
]);

function operationTitle(
  op: CloudOperationType,
  provider: CloudProvider,
  hasBurstGroup = false,
): string {
  switch (op) {
    case 'cloud_vlm_tag':
      return 'Accelerate AI Tagging with Cloud AI';
    case 'cloud_burst_score':
      if (hasBurstGroup) {
        return provider === 'gemini'
          ? 'Pick Best Burst Shot (Gemini)'
          : provider === 'anthropic'
            ? 'Pick Best Burst Shot (Claude)'
            : 'Pick Best Burst Shot (Cloud AI)';
      }
      return provider === 'gemini'
        ? 'Pick Best Shot (Gemini)'
        : provider === 'anthropic'
          ? 'Pick Best Shot (Claude)'
          : 'Pick Best Shot (Cloud AI)';
    case 'cloud_edit_propose':
      return provider === 'openai_compat'
        ? 'Suggest Photo Edits (OpenAI-Compatible)'
        : provider === 'anthropic'
          ? 'Suggest Photo Edits (Anthropic Claude)'
          : 'Suggest Photo Edits (Google Gemini)';
    case 'cloud_cleanup_nano':
      return 'Generative Edit / Cleanup (Nano Banana 3)';
    case 'cloud_book_curate':
      return provider === 'gemini'
        ? 'Curate Photo Book (Gemini)'
        : provider === 'anthropic'
          ? 'Curate Photo Book (Claude)'
          : 'Curate Photo Book (Cloud AI)';
    case 'cloud_synthesize_best':
      return 'Synthesize Best Photo (Best Take)';
    case 'cloud_ask':
      return 'Ask Mirrormere (Cloud AI)';
  }
}

function formatEstimateFooterNote(providerDisplay: string, pricingNote: string): string {
  const prov = providerDisplay.trim();
  let note = pricingNote.trim();
  if (!prov) return note;
  if (!note) return prov;
  const escaped = prov.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const dupPrefix = new RegExp(`^(?:${escaped}\\s*[·•\\-|:]\\s*)+`, 'i');
  note = note.replace(dupPrefix, '').trim();
  if (!note || note.toLowerCase() === prov.toLowerCase()) return prov;
  return `${prov} · ${note}`;
}

function formatPayloadSize(mb: number): string {
  if (mb >= 1024) {
    return `${(mb / 1024).toFixed(2)} GB`;
  }
  return `${mb.toFixed(2)} MB`;
}

function resolveDefaultModel(
  op: CloudOperationType | undefined,
  provider: CloudProvider,
  defaultReasoningModel: string,
  defaultTagModel: string,
  openAiCompatModel: string,
  openAiCompatReasoningModel: string,
  anthropicModel = 'claude-haiku-4-5',
  anthropicReasoningModel = 'claude-sonnet-4-6',
): string {
  if (op === 'cloud_cleanup_nano' || op === 'cloud_synthesize_best') {
    return 'gemini-nano-banana-3';
  }
  if (provider === 'openai_compat') {
    if (op === 'cloud_vlm_tag') {
      return openAiCompatModel;
    }
    return openAiCompatReasoningModel.trim() || openAiCompatModel;
  }
  if (provider === 'anthropic') {
    if (op === 'cloud_vlm_tag') {
      return anthropicModel.trim() || 'claude-haiku-4-5';
    }
    return anthropicReasoningModel.trim() || anthropicModel.trim() || 'claude-sonnet-4-6';
  }
  if (op === 'cloud_vlm_tag') {
    return defaultTagModel;
  }
  return defaultReasoningModel;
}

function resolveInitialProvider(
  launch: CloudApprovalLaunch | null,
  defaultCloudProvider: CloudProvider,
  defaultTagProvider?: CloudProvider,
  defaultReasoningProvider?: CloudProvider,
): CloudProvider {
  if (
    launch?.operationType === 'cloud_cleanup_nano' ||
    launch?.operationType === 'cloud_synthesize_best'
  ) {
    return 'gemini';
  }
  if (launch?.provider) {
    return launch.provider;
  }
  if (launch?.operationType === 'cloud_vlm_tag') {
    return defaultTagProvider ?? defaultCloudProvider;
  }
  return defaultReasoningProvider ?? defaultCloudProvider;
}

export function CloudApprovalModal({
  launch,
  defaultAttachLikenessRefs = true,
  defaultCloudProvider = 'gemini',
  defaultTagProvider,
  defaultReasoningProvider,
  geminiConfigured = false,
  openAiCompatConfigured = false,
  anthropicConfigured = false,
  defaultReasoningModel = 'gemini-4-neon',
  defaultTagModel = 'gemini-3.8-flash',
  openAiCompatModel = '',
  openAiCompatReasoningModel = '',
  anthropicModel = 'claude-haiku-4-5',
  anthropicReasoningModel = 'claude-sonnet-4-6',
  initialOutputResolution,
  availableYears = [],
  onClose,
  onApproved,
}: CloudApprovalModalProps) {
  const isBulkTagOp = launch?.operationType === 'cloud_vlm_tag';
  const isSynthesizeOp = launch?.operationType === 'cloud_synthesize_best';
  const isImageOp =
    launch?.operationType === 'cloud_cleanup_nano' ||
    launch?.operationType === 'cloud_synthesize_best';
  const isBookOp = launch?.operationType === 'cloud_book_curate';

  const isEditProposeOp = launch?.operationType === 'cloud_edit_propose';
  const launchInstruction =
    (launch?.instructionPrompt ?? launch?.instruction ?? '').trim() || undefined;

  const initialProvider: CloudProvider = resolveInitialProvider(
    launch,
    defaultCloudProvider,
    defaultTagProvider,
    defaultReasoningProvider,
  );

  const [provider, setProvider] = useState<CloudProvider>(initialProvider);
  const [modelId, setModelId] = useState<string>(
    resolveDefaultModel(
      launch?.operationType,
      initialProvider,
      defaultReasoningModel,
      defaultTagModel,
      openAiCompatModel,
      openAiCompatReasoningModel,
      anthropicModel,
      anthropicReasoningModel,
    ),
  );
  const [customModelMode, setCustomModelMode] = useState<boolean>(false);
  const customModelModeRef = useRef<boolean>(false);
  const [fetchedModels, setFetchedModels] = useState<CloudModelOption[]>(
    () => getCachedCloudModels(initialProvider) ?? [],
  );
  const [loadingModels, setLoadingModels] = useState<boolean>(false);
  const modelsReqIdRef = useRef<number>(0);
  const [batchLimit, setBatchLimit] = useState<number>(launch?.batchLimit ?? 500);
  const [allRemaining, setAllRemaining] = useState<boolean>(Boolean(launch?.allRemaining));
  const [yearFilter, setYearFilter] = useState<number | null>(launch?.yearFilter ?? null);
  const [resolution, setResolution] = useState<CloudOutputResolution>(
    launch?.initialOutputResolution ?? initialOutputResolution ?? '4K',
  );
  const [baseAssetId, setBaseAssetId] = useState<number | null>(
    launch?.baseAssetId ?? launch?.assets[0]?.id ?? null,
  );
  const [guidancePrompt, setGuidancePrompt] = useState<string>(launchInstruction ?? '');
  const [pseudonymizePeople, setPseudonymizePeople] = useState<boolean>(
    launch?.pseudonymizePeople ?? true,
  );
  const [attachLikenessRefs, setAttachLikenessRefs] = useState<boolean>(
    launch?.attachLikenessRefs ?? defaultAttachLikenessRefs,
  );
  const [discoveredRefs, setDiscoveredRefs] = useState<LikenessReferenceOut[]>([]);
  const [selectedRefFaceIds, setSelectedRefFaceIds] = useState<number[]>([]);
  const [estimate, setEstimate] = useState<CloudEstimateResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflictNotice, setConflictNotice] = useState<string | null>(null);
  const [approval, setApproval] = useState<CloudApprovalOut | null>(null);

  useEffect(() => {
    if (!launch) return;
    const nextProvider: CloudProvider = resolveInitialProvider(
      launch,
      defaultCloudProvider,
      defaultTagProvider,
      defaultReasoningProvider,
    );
    customModelModeRef.current = false;
    setCustomModelMode(false);
    setProvider(nextProvider);
    setFetchedModels(getCachedCloudModels(nextProvider) ?? []);
    setModelId(
      resolveDefaultModel(
        launch.operationType,
        nextProvider,
        defaultReasoningModel,
        defaultTagModel,
        openAiCompatModel,
        openAiCompatReasoningModel,
        anthropicModel,
        anthropicReasoningModel,
      ),
    );
    setBatchLimit(launch.batchLimit ?? 500);
    setAllRemaining(Boolean(launch.allRemaining));
    setYearFilter(launch.yearFilter ?? null);
    setResolution(launch.initialOutputResolution ?? initialOutputResolution ?? '4K');
    setBaseAssetId(launch.baseAssetId ?? launch.assets[0]?.id ?? null);
    setGuidancePrompt((launch.instructionPrompt ?? launch.instruction ?? '').trim());
    setPseudonymizePeople(launch.pseudonymizePeople ?? true);
    setAttachLikenessRefs(launch.attachLikenessRefs ?? defaultAttachLikenessRefs);
    setDiscoveredRefs([]);
    setSelectedRefFaceIds([]);
    setApproval(null);
    setError(null);
    setConflictNotice(null);
  }, [
    launch,
    defaultAttachLikenessRefs,
    defaultCloudProvider,
    defaultTagProvider,
    defaultReasoningProvider,
    defaultReasoningModel,
    defaultTagModel,
    openAiCompatModel,
    openAiCompatReasoningModel,
    initialOutputResolution,
  ]);

  const activeProviderForEffects: CloudProvider = isImageOp ? 'gemini' : provider;
  const activeProviderConfigured =
    activeProviderForEffects === 'openai_compat' ? openAiCompatConfigured : geminiConfigured;
  const estimateAllowsModelFetch = Boolean(
    estimate && !estimate.offline_mode && estimate.api_key_configured,
  );

  const loadProviderModels = useCallback(
    async (targetProvider: CloudProvider, forceRefresh: boolean) => {
      if (!forceRefresh) {
        const cached = getCachedCloudModels(targetProvider);
        if (cached) {
          setFetchedModels(cached);
          return;
        }
      }
      const reqId = ++modelsReqIdRef.current;
      setLoadingModels(true);
      try {
        const res = await apiClient.listCloudModels(targetProvider);
        if (reqId !== modelsReqIdRef.current) return;
        const models = Array.isArray(res?.models) ? res.models : [];
        setCachedCloudModels(targetProvider, models);
        setFetchedModels(models);
      } catch {
        // Non-blocking: fall back to configured & built-in models
      } finally {
        if (reqId === modelsReqIdRef.current) {
          setLoadingModels(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    if (!launch || isImageOp) return;
    if (estimate?.offline_mode) return;
    const cached = getCachedCloudModels(activeProviderForEffects);
    if (cached) {
      setFetchedModels(cached);
      return;
    }
    setFetchedModels([]);
    if (!activeProviderConfigured && !estimateAllowsModelFetch) {
      return;
    }
    void loadProviderModels(activeProviderForEffects, false);
  }, [
    launch,
    isImageOp,
    activeProviderForEffects,
    activeProviderConfigured,
    estimateAllowsModelFetch,
    estimate?.offline_mode,
    loadProviderModels,
  ]);

  useEffect(() => {
    if (!launch) return;
    let cancelled = false;
    setError(null);

    const runEstimate = () => {
      if (cancelled) return;
      setLoading(true);
      const effectiveBaseId =
        launch.operationType === 'cloud_synthesize_best'
          ? (baseAssetId ?? launch.baseAssetId ?? launch.assets[0]?.id)
          : undefined;
      const effectiveProvider: CloudProvider = isImageOp ? 'gemini' : provider;
      const effectiveModelId =
        effectiveProvider === 'openai_compat'
          ? modelId.trim() || undefined
          : modelId.trim() || undefined;

      apiClient
        .estimateCloud({
          operation_type: launch.operationType,
          asset_ids: launch.assets.map((a) => a.id),
          provider: effectiveProvider,
          batch_limit: isBulkTagOp && !allRemaining ? batchLimit : undefined,
          all_remaining: isBulkTagOp && allRemaining ? true : undefined,
          year_filter: isBulkTagOp ? yearFilter : undefined,
          collection_id: isBulkTagOp ? launch.collectionId : undefined,
          base_asset_id: effectiveBaseId,
          burst_group_id: launch.burstGroupId,
          book_id: launch.bookId,
          pseudonymize_people: isBookOp ? pseudonymizePeople : undefined,
          attach_likeness_refs: isImageOp ? attachLikenessRefs : undefined,
          model_id: effectiveModelId,
          instruction: launchInstruction,
          instruction_prompt: launchInstruction,
          proposal_id: launch.proposalId,
          output_resolution: isImageOp ? resolution : undefined,
        })
        .then((res) => {
          if (cancelled) return;
          setEstimate(res);
          if (isImageOp && res.likeness_references && res.likeness_references.length > 0) {
            setDiscoveredRefs(res.likeness_references);
            setSelectedRefFaceIds((prev) =>
              prev.length > 0 ? prev : res.likeness_references!.map((r) => r.face_id),
            );
          }
        })
        .catch((err) => {
          if (!cancelled) {
            setEstimate(null);
            setError(`Estimate failed: ${String(err)}`);
          }
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    };

    if (customModelModeRef.current) {
      const timer = setTimeout(runEstimate, CUSTOM_MODEL_DEBOUNCE_MS);
      return () => {
        cancelled = true;
        clearTimeout(timer);
      };
    }

    runEstimate();
    return () => {
      cancelled = true;
    };
  }, [
    launch,
    provider,
    modelId,
    batchLimit,
    allRemaining,
    yearFilter,
    resolution,
    isBulkTagOp,
    isImageOp,
    isBookOp,
    pseudonymizePeople,
    attachLikenessRefs,
    baseAssetId,
  ]);

  const activeProvider: CloudProvider = isImageOp ? 'gemini' : provider;

  const visionModels = useMemo(
    () => filterVisionModels(activeProvider, fetchedModels),
    [activeProvider, fetchedModels],
  );

  const tierPresets = useMemo(
    () =>
      resolveProviderTierPresets({
        provider: activeProvider,
        defaultTagModel,
        defaultReasoningModel,
        openAiCompatModel,
        openAiCompatReasoningModel,
        anthropicModel,
        anthropicReasoningModel,
        visionModels,
      }),
    [
      activeProvider,
      defaultTagModel,
      defaultReasoningModel,
      openAiCompatModel,
      openAiCompatReasoningModel,
      anthropicModel,
      anthropicReasoningModel,
      visionModels,
    ],
  );

  const modelSelectOptions = useMemo(() => {
    const opts: Array<{ value: string; label: string }> = [];
    const seen = new Set<string>();
    const modelMap = new Map(visionModels.map((m) => [m.id, m]));

    const formatWithTag = (id: string, suffix?: string): string => {
      const found = modelMap.get(id);
      const base = found
        ? formatCloudModelOptionLabel(activeProvider, found)
        : activeProvider === 'gemini'
          ? formatCloudModelName(id)
          : id;
      return suffix ? `${base} · ${suffix}` : base;
    };

    const addOption = (id: string, suffix?: string) => {
      const trimmed = id.trim();
      if (!trimmed || seen.has(trimmed)) return;
      seen.add(trimmed);
      opts.push({ value: trimmed, label: formatWithTag(trimmed, suffix) });
    };

    if (tierPresets.fastModel) {
      addOption(tierPresets.fastModel, 'Fast / Normal');
    }
    if (tierPresets.strongModel && tierPresets.strongModel !== tierPresets.fastModel) {
      addOption(tierPresets.strongModel, 'Strong');
    }

    if (activeProvider === 'gemini') {
      const builtins = isBulkTagOp ? TAG_MODELS : REASONING_MODELS;
      for (const m of builtins) {
        addOption(m);
      }
    }

    for (const m of visionModels) {
      addOption(m.id);
    }

    const currentTrimmed = modelId.trim();
    if (currentTrimmed && !customModelMode && !seen.has(currentTrimmed)) {
      addOption(currentTrimmed);
    }

    return opts;
  }, [activeProvider, isBulkTagOp, tierPresets, visionModels, modelId, customModelMode]);

  if (!launch) return null;

  const trimmedModelId = modelId.trim();
  const activeTier: 'fast' | 'strong' | null = (() => {
    if (customModelMode || !trimmedModelId) return null;
    if (
      tierPresets.fastModel &&
      tierPresets.strongModel &&
      tierPresets.fastModel === tierPresets.strongModel
    ) {
      if (trimmedModelId === tierPresets.fastModel) {
        return isBulkTagOp ? 'fast' : 'strong';
      }
      return null;
    }
    if (tierPresets.strongModel && trimmedModelId === tierPresets.strongModel) {
      return 'strong';
    }
    if (tierPresets.fastModel && trimmedModelId === tierPresets.fastModel) {
      return 'fast';
    }
    return null;
  })();

  const configuredProviderCount =
    Number(geminiConfigured) + Number(openAiCompatConfigured) + Number(anthropicConfigured);
  const showProviderToggle =
    !isImageOp &&
    PROVIDER_SWITCHABLE_OPS.has(launch.operationType) &&
    (isBulkTagOp || configuredProviderCount >= 2);

  const yearOptions =
    availableYears.length > 0
      ? availableYears
      : Array.from({ length: 12 }, (_, idx) => new Date().getFullYear() - idx);

  const handleSelectProvider = (nextProvider: CloudProvider) => {
    customModelModeRef.current = false;
    setCustomModelMode(false);
    setProvider(nextProvider);
    setModelId(
      resolveDefaultModel(
        launch.operationType,
        nextProvider,
        defaultReasoningModel,
        defaultTagModel,
        openAiCompatModel,
        openAiCompatReasoningModel,
        anthropicModel,
        anthropicReasoningModel,
      ),
    );
  };

  const handlePickPresetModel = (nextModel: string) => {
    customModelModeRef.current = false;
    setCustomModelMode(false);
    setModelId(nextModel);
  };

  const noUntaggedMatch = isBulkTagOp && estimate !== null && estimate.asset_count === 0;

  const blockedReason = estimate
    ? estimate.offline_mode
      ? 'Offline Mode is ON. Turn off Offline Mode in Settings → Cloud AI & Privacy to approve cloud requests.'
      : !estimate.api_key_configured
        ? activeProvider === 'openai_compat'
          ? 'No OpenAI-Compatible API key saved. Add your API key in Settings → Cloud AI & Privacy first.'
          : activeProvider === 'anthropic'
            ? 'No Anthropic API key saved. Add your Claude API key in Settings → Cloud AI & Privacy first.'
            : 'No Gemini API key saved. Add your API key in Settings → Cloud AI & Privacy first.'
        : estimate.would_exceed_budget
          ? `Exceeds remaining monthly budget ($${estimate.remaining_budget_usd.toFixed(2)}) — raise monthly cap in Settings → Cloud AI or pick a smaller batch (est. $${estimate.estimated_cost_usd.toFixed(4)}).`
          : null
    : null;

  const canConfirm = Boolean(
    estimate &&
      !blockedReason &&
      !noUntaggedMatch &&
      !loading &&
      !submitting &&
      !approval &&
      !conflictNotice,
  );

  const handleConfirm = async () => {
    if (!estimate || blockedReason || noUntaggedMatch) return;
    setSubmitting(true);
    setError(null);
    setConflictNotice(null);
    try {
      const effectiveInstruction = isSynthesizeOp
        ? guidancePrompt.trim() || undefined
        : launchInstruction;
      const effectiveBaseId = isSynthesizeOp
        ? (baseAssetId ?? launch.baseAssetId ?? launch.assets[0]?.id)
        : undefined;
      const effectiveAttachLikeness =
        isImageOp && discoveredRefs.length > 0
          ? attachLikenessRefs && selectedRefFaceIds.length > 0
          : isImageOp
            ? attachLikenessRefs
            : undefined;
      const effectiveModelId =
        activeProvider === 'openai_compat'
          ? modelId.trim() || estimate.model_id || undefined
          : modelId;

      const res = await apiClient.approveCloud({
        operation_type: launch.operationType,
        asset_ids: launch.assets.map((a) => a.id),
        provider: activeProvider,
        batch_limit: isBulkTagOp && !allRemaining ? batchLimit : undefined,
        all_remaining: isBulkTagOp && allRemaining ? true : undefined,
        year_filter: isBulkTagOp ? yearFilter : undefined,
        collection_id: isBulkTagOp ? launch.collectionId : undefined,
        base_asset_id: effectiveBaseId,
        burst_group_id: launch.burstGroupId,
        book_id: launch.bookId,
        pseudonymize_people: isBookOp ? pseudonymizePeople : undefined,
        attach_likeness_refs: effectiveAttachLikeness,
        reference_face_ids: isImageOp
          ? effectiveAttachLikeness
            ? selectedRefFaceIds
            : []
          : undefined,
        model_id: effectiveModelId,
        proxy_tier: estimate.proxy_tier,
        instruction: effectiveInstruction,
        instruction_prompt: effectiveInstruction,
        proposal_id: launch.proposalId,
        output_resolution: isImageOp ? resolution : undefined,
        user_confirmed: true,
        max_budget_usd: Math.max(0.05, Number((estimate.estimated_cost_usd * 1.5).toFixed(4))),
        sync_execute: isBulkTagOp
          ? false
          : launch.syncExecute !== undefined
            ? launch.syncExecute
            : isSynthesizeOp
              ? true
              : undefined,
      });
      const enriched: CloudApprovalResult = {
        ...res,
        operation_type: launch.operationType,
        asset_ids: launch.assets.map((a) => a.id),
        base_asset_id: effectiveBaseId ?? null,
        output_resolution: isImageOp ? resolution : undefined,
        provider: res.provider ?? activeProvider,
        model_id: res.model_id || effectiveModelId || '',
        instruction_prompt: effectiveInstruction ?? null,
      };
      setApproval(res);
      onApproved?.(enriched);
      launch.onCompleted?.(enriched);
    } catch (err) {
      const status =
        err instanceof ApiError
          ? err.status
          : typeof err === 'object' && err !== null && 'status' in err
            ? Number((err as { status: unknown }).status)
            : null;
      if (status === 409) {
        const msg =
          err instanceof Error && err.message && !err.message.startsWith('HTTP ')
            ? err.message
            : 'A cloud edit request is already running for this photo.';
        setConflictNotice(
          `${msg} Close this dialog to watch live progress in the Edit panel.`,
        );
      } else {
        setError(`Approval failed: ${String(err)}`);
      }
    } finally {
      setSubmitting(false);
    }
  };

  const budgetPct =
    estimate && estimate.monthly_budget_usd > 0
      ? Math.min(
          100,
          ((estimate.monthly_spent_usd + estimate.estimated_cost_usd) /
            estimate.monthly_budget_usd) *
            100,
        )
      : 0;

  const untaggedRemaining = estimate?.untagged_total;
  const queuedBatchCount =
    estimate?.asset_count ?? (allRemaining ? (untaggedRemaining ?? 0) : batchLimit);
  const providerDisplay =
    estimate?.provider_label ?? formatCloudProvider(estimate?.provider ?? activeProvider);

  const selectValue = customModelMode
    ? CUSTOM_MODEL_OPTION
    : modelSelectOptions.some((o) => o.value === trimmedModelId)
      ? trimmedModelId
      : (modelSelectOptions[0]?.value ?? CUSTOM_MODEL_OPTION);

  const presetBadgeLabel = (id: string | null): string => {
    if (!id) return 'Not set';
    return activeProvider === 'gemini' ? formatCloudModelName(id) : id;
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Cloud AI Approval Gate"
      data-testid="cloud-approval-modal"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl max-h-[90vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-start justify-between gap-2">
          <div className="space-y-0.5 min-w-0">
            <div className="flex items-center gap-2">
              <Cloud className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
              <h2 className="text-sm font-semibold">
                {operationTitle(
                  launch.operationType,
                  activeProvider,
                  launch.burstGroupId !== undefined && launch.burstGroupId !== null,
                )}
              </h2>
            </div>
            {isBulkTagOp && (
              <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                Tags a batch of untagged photos in parallel using resized previews (location &amp;
                camera info stripped). Local AI won&apos;t re-tag photos already completed by Cloud
                AI.
              </p>
            )}
            {isSynthesizeOp && (
              <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                Combines the sharpest details, open eyes, and best expressions from your selected
                photos into one natural composite using Nano Banana 3. All original photos remain
                untouched.
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close cloud approval modal"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] shrink-0"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-4 space-y-4 overflow-y-auto">
          {/* Privacy Guarantee Badge */}
          <div
            data-testid="cloud-privacy-badge"
            className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius"
          >
            <ShieldCheck className="w-4 h-4 shrink-0" />
            <span className="font-medium">
              {launch.operationType === 'cloud_ask'
                ? 'Question & catalog summaries only · original photos never leave your computer'
                : 'Resized preview only · GPS & camera info stripped · original never leaves your computer'}
            </span>
          </div>

          {/* Provider Selector (for bulk tagging or when both Gemini & OpenAI-Compatible are configured) */}
          {showProviderToggle && (
            <div className="space-y-1.5" data-testid="cloud-modal-provider-selector">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                Cloud AI Provider
              </span>
              <div
                role="group"
                aria-label="Choose Cloud AI provider"
                className="grid grid-cols-3 gap-1.5 p-1 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <button
                  type="button"
                  disabled={Boolean(approval) || submitting}
                  aria-pressed={activeProvider === 'gemini'}
                  data-testid="cloud-modal-provider-gemini"
                  onClick={() => handleSelectProvider('gemini')}
                  className={`py-1.5 px-2.5 text-xs font-medium mm-radius transition-colors ${
                    activeProvider === 'gemini'
                      ? 'bg-[var(--mm-accent)] text-[#11121a]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  Google Gemini
                </button>
                <button
                  type="button"
                  disabled={Boolean(approval) || submitting}
                  aria-pressed={activeProvider === 'anthropic'}
                  data-testid="cloud-modal-provider-anthropic"
                  onClick={() => handleSelectProvider('anthropic')}
                  className={`py-1.5 px-2.5 text-xs font-medium mm-radius transition-colors ${
                    activeProvider === 'anthropic'
                      ? 'bg-[var(--mm-accent)] text-[#11121a]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  Anthropic Claude
                </button>
                <button
                  type="button"
                  disabled={Boolean(approval) || submitting}
                  aria-pressed={activeProvider === 'openai_compat'}
                  data-testid="cloud-modal-provider-openai_compat"
                  onClick={() => handleSelectProvider('openai_compat')}
                  className={`py-1.5 px-2.5 text-xs font-medium mm-radius transition-colors ${
                    activeProvider === 'openai_compat'
                      ? 'bg-[var(--mm-accent)] text-[#11121a]'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  OpenAI-Compatible
                </button>
              </div>
            </div>
          )}

          {/* Bulk Cloud Tagging Batch Size & Year Filter */}
          {isBulkTagOp && (
            <div
              data-testid="cloud-bulk-tag-controls"
              className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
            >
              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    Batch Size
                  </span>
                  {untaggedRemaining !== undefined && (
                    <span
                      data-testid="cloud-untagged-remaining"
                      className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]"
                    >
                      {untaggedRemaining.toLocaleString()} untagged remaining
                    </span>
                  )}
                </div>
                <div
                  role="group"
                  aria-label="Batch size"
                  className="grid grid-cols-3 gap-1.5"
                >
                  {BATCH_SIZE_OPTIONS.map((size) => {
                    const selected = !allRemaining && batchLimit === size;
                    return (
                      <button
                        key={size}
                        type="button"
                        disabled={Boolean(approval) || submitting}
                        aria-pressed={selected}
                        data-testid={`cloud-batch-size-${size}`}
                        onClick={() => {
                          setAllRemaining(false);
                          setBatchLimit(size);
                        }}
                        className={`py-1.5 px-2 font-mono-tabular text-[11px] font-medium border mm-radius transition-colors ${
                          selected
                            ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                        }`}
                      >
                        {size.toLocaleString()}
                      </button>
                    );
                  })}
                  <button
                    type="button"
                    disabled={Boolean(approval) || submitting}
                    aria-pressed={allRemaining}
                    data-testid="cloud-batch-size-all"
                    title={
                      untaggedRemaining !== undefined
                        ? `Queue all ${untaggedRemaining.toLocaleString()} remaining untagged photos`
                        : 'Queue all remaining untagged photos'
                    }
                    onClick={() => setAllRemaining(true)}
                    className={`py-1.5 px-2 text-[11px] font-medium border mm-radius transition-colors whitespace-nowrap ${
                      allRemaining
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                    }`}
                  >
                    All Remaining
                  </button>
                </div>
              </div>

              <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                <span className="text-[11px] text-[var(--mm-fg-muted)]">
                  Year Filter (Optional)
                </span>
                <select
                  aria-label="Filter untagged photos by year"
                  data-testid="cloud-bulk-year-filter"
                  value={yearFilter === null ? '' : String(yearFilter)}
                  disabled={Boolean(approval) || submitting}
                  onChange={(e) => {
                    const raw = e.target.value;
                    setYearFilter(raw ? Number(raw) : null);
                  }}
                  className="h-7 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius text-[11px] font-mono-tabular"
                >
                  <option value="">All years</option>
                  {yearOptions.map((y) => (
                    <option key={y} value={y}>
                      {y}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}

          {/* Model & Resolution Selectors */}
          {isImageOp ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Model</span>
                <select
                  aria-label="Cloud model"
                  value={IMAGE_MODELS.includes(modelId) ? modelId : IMAGE_MODELS[0]}
                  onChange={(e) => setModelId(e.target.value)}
                  disabled={Boolean(approval)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {IMAGE_MODELS.map((m) => (
                    <option key={m} value={m}>
                      {formatCloudModelName(m)}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Output Resolution
                </span>
                <select
                  aria-label="Output resolution"
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value as CloudOutputResolution)}
                  disabled={Boolean(approval)}
                  className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  <option value="1K">1K ($0.0336)</option>
                  <option value="2K">2K ($0.0504)</option>
                  <option value="4K">4K ($0.1130)</option>
                </select>
              </label>
            </div>
          ) : (
            <div className="space-y-2" data-testid="cloud-model-picker">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Model</span>
                <button
                  type="button"
                  data-testid="cloud-model-refresh-btn"
                  aria-label="Refresh available models"
                  disabled={loadingModels || Boolean(approval) || submitting || Boolean(estimate?.offline_mode)}
                  onClick={() => void loadProviderModels(activeProvider, true)}
                  title="Refresh vision models from provider"
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] border border-[var(--mm-border)] hover:border-[var(--mm-accent)]/60 bg-[var(--mm-bg)] mm-radius disabled:opacity-40 transition-colors"
                >
                  <RefreshCw className={`w-3 h-3 ${loadingModels ? 'animate-spin' : ''}`} />
                  <span>{loadingModels ? 'Refreshing…' : 'Refresh'}</span>
                </button>
              </div>

              {/* Quick-Pick Tier Pills: Fast / Normal vs Strong */}
              <div
                role="group"
                aria-label="Model speed and quality presets"
                data-testid="cloud-model-tier-pills"
                className="grid grid-cols-2 gap-1.5"
              >
                <button
                  type="button"
                  data-testid="cloud-model-preset-fast"
                  aria-pressed={activeTier === 'fast'}
                  disabled={Boolean(approval) || submitting || !tierPresets.fastModel}
                  onClick={() => handlePickPresetModel(tierPresets.fastModel)}
                  className={`flex items-center justify-between gap-1.5 px-2.5 py-1.5 border mm-radius text-left transition-colors disabled:opacity-45 ${
                    activeTier === 'fast'
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-fg)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                  }`}
                >
                  <span className="inline-flex items-center gap-1 font-medium shrink-0">
                    <Zap className="w-3 h-3 text-[var(--mm-accent)]" />
                    <span>Fast / Normal</span>
                  </span>
                  <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate">
                    {presetBadgeLabel(tierPresets.fastModel)}
                  </span>
                </button>

                <button
                  type="button"
                  data-testid="cloud-model-preset-strong"
                  aria-pressed={activeTier === 'strong'}
                  disabled={Boolean(approval) || submitting || !tierPresets.strongModel}
                  title={
                    tierPresets.strongModel
                      ? `Use strong model: ${tierPresets.strongModel}`
                      : 'Fetch models or set Photo Review & Strong Model in Settings → Cloud AI'
                  }
                  onClick={() => {
                    if (tierPresets.strongModel) {
                      handlePickPresetModel(tierPresets.strongModel);
                    }
                  }}
                  className={`flex items-center justify-between gap-1.5 px-2.5 py-1.5 border mm-radius text-left transition-colors disabled:opacity-45 ${
                    activeTier === 'strong'
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-fg)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                  }`}
                >
                  <span className="inline-flex items-center gap-1 font-medium shrink-0">
                    <Sparkles className="w-3 h-3 text-[var(--mm-accent)]" />
                    <span>Strong</span>
                  </span>
                  <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate">
                    {tierPresets.strongModel
                      ? presetBadgeLabel(tierPresets.strongModel)
                      : loadingModels
                        ? 'Loading…'
                        : 'Set in Settings'}
                  </span>
                </button>
              </div>

              {/* Vision Model Dropdown + Custom Fallback */}
              <select
                aria-label="Cloud model"
                data-testid="cloud-model-select"
                value={selectValue}
                onChange={(e) => {
                  const next = e.target.value;
                  if (next === CUSTOM_MODEL_OPTION) {
                    customModelModeRef.current = true;
                    setCustomModelMode(true);
                  } else {
                    customModelModeRef.current = false;
                    setCustomModelMode(false);
                    setModelId(next);
                  }
                }}
                disabled={Boolean(approval) || submitting}
                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              >
                {modelSelectOptions.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
                <option value={CUSTOM_MODEL_OPTION}>Custom model ID…</option>
              </select>

              {customModelMode && (
                <input
                  type="text"
                  spellCheck={false}
                  autoComplete="off"
                  autoCorrect="off"
                  autoCapitalize="off"
                  aria-label="Custom cloud model ID"
                  data-testid="cloud-model-custom-input"
                  value={modelId}
                  onChange={(e) => setModelId(e.target.value)}
                  disabled={Boolean(approval) || submitting}
                  placeholder={estimate?.model_id || 'Enter custom model ID (e.g. qwen4-max)'}
                  className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-accent)]/70 focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              )}
            </div>
          )}

          {isBookOp && (
            <label className="flex items-center gap-2 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
              <input
                type="checkbox"
                checked={pseudonymizePeople}
                disabled={Boolean(approval)}
                onChange={(e) => setPseudonymizePeople(e.target.checked)}
                aria-label="Pseudonymize people names"
                className="accent-[var(--mm-accent)]"
              />
              <span>
                Hide people&apos;s real names (replaces with <code>Person_A</code>,{' '}
                <code>Person_B</code> before sending)
              </span>
            </label>
          )}

          {isSynthesizeOp ? (
            <label className="block space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                Guidance (Optional)
              </span>
              <input
                type="text"
                aria-label="Best Take guidance prompt"
                value={guidancePrompt}
                onChange={(e) => setGuidancePrompt(e.target.value)}
                disabled={Boolean(approval) || submitting}
                placeholder="Everyone smiling with eyes open, natural lighting"
                className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-xs"
              />
            </label>
          ) : (
            launchInstruction && (
              <div
                data-testid={
                  isEditProposeOp ? 'cloud-requested-look-preview' : 'cloud-instruction-preview'
                }
                className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/8 mm-radius"
              >
                <span className="text-[10px] uppercase tracking-wider text-[var(--mm-accent)] font-semibold block mb-0.5">
                  {isEditProposeOp ? 'Requested Look / Direction' : 'Instruction'}
                </span>
                <p className="text-xs text-[var(--mm-fg)] leading-snug">{launchInstruction}</p>
              </div>
            )
          )}

          {/* Bulk Tagging Summary OR Asset Preview Strip */}
          {isBulkTagOp ? (
            estimate && (
              <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)] px-1">
                <span>
                  Selected batch:{' '}
                  <strong className="text-[var(--mm-fg)] font-mono-tabular">
                    {estimate.asset_count.toLocaleString()}
                  </strong>{' '}
                  {estimate.asset_count === 1 ? 'photo' : 'photos'}
                  {yearFilter ? ` (${yearFilter})` : ''}
                </span>
                <span className="font-mono-tabular">
                  Resized preview (max {estimate.max_proxy_long_edge}px ·{' '}
                  {formatPayloadSize(estimate.estimated_payload_mb)})
                </span>
              </div>
            )
          ) : (
            (launch.assets.length > 0 || launch.operationType !== 'cloud_ask') && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)]">
                  <span>
                    Photos included ({launch.assets.length})
                    {isSynthesizeOp && ' · click a photo to set base framing'}
                  </span>
                  {estimate && (
                    <span className="font-mono-tabular">
                      Resized preview (max {estimate.max_proxy_long_edge}px ·{' '}
                      {estimate.estimated_payload_mb.toFixed(2)} MB)
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1.5 overflow-x-auto py-0.5">
                  {launch.assets.slice(0, 8).map((a) => {
                    const isBase =
                      isSynthesizeOp &&
                      a.id === (baseAssetId ?? launch.baseAssetId ?? launch.assets[0]?.id);
                    return (
                      <button
                        key={a.id}
                        type="button"
                        disabled={!isSynthesizeOp || Boolean(approval) || submitting}
                        onClick={() => isSynthesizeOp && setBaseAssetId(a.id)}
                        title={
                          isSynthesizeOp
                            ? `${a.filename}${isBase ? ' (Base Framing)' : ' — click to use as base framing'}`
                            : a.filename
                        }
                        className={`relative w-14 h-14 shrink-0 overflow-hidden mm-radius border bg-[var(--mm-bg)] ${
                          isBase
                            ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/60'
                            : 'border-[var(--mm-border)]'
                        } ${isSynthesizeOp ? 'cursor-pointer' : 'cursor-default'}`}
                      >
                        {a.micro_url || a.grid_url ? (
                          <img
                            src={a.micro_url || a.grid_url || ''}
                            alt={a.filename}
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <div className="w-full h-full flex items-center justify-center text-[9px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            #{a.id}
                          </div>
                        )}
                        {isBase && (
                          <span className="absolute bottom-0 inset-x-0 bg-[var(--mm-accent)] text-[#11121a] text-[9px] font-semibold text-center leading-tight py-0.5">
                            Base
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
            )
          )}

          {/* Likeness Reference Picker for Nano Banana 3 */}
          {isImageOp && discoveredRefs.length > 0 && (
            <div
              data-testid="cloud-likeness-references"
              className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 mm-radius space-y-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                  <ScanFace className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Likeness References (Keep Faces Authentic)</span>
                </div>
                <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg)] cursor-pointer">
                  <input
                    type="checkbox"
                    aria-label="Attach local face references"
                    checked={attachLikenessRefs}
                    disabled={Boolean(approval) || submitting}
                    onChange={(e) => setAttachLikenessRefs(e.target.checked)}
                    className="accent-[var(--mm-accent)]"
                  />
                  <span>Attach local face references</span>
                </label>
              </div>

              <div
                className={`grid grid-cols-1 sm:grid-cols-2 gap-2 transition-opacity ${
                  attachLikenessRefs ? 'opacity-100' : 'opacity-45'
                }`}
              >
                {discoveredRefs.map((ref) => {
                  const checked = attachLikenessRefs && selectedRefFaceIds.includes(ref.face_id);
                  return (
                    <label
                      key={ref.face_id}
                      data-testid={`likeness-ref-card-${ref.face_id}`}
                      className={`flex items-center gap-2.5 p-2 border mm-radius transition-colors ${
                        checked
                          ? 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/10'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60'
                      } ${!attachLikenessRefs || approval || submitting ? 'cursor-not-allowed' : 'cursor-pointer'}`}
                    >
                      <input
                        type="checkbox"
                        aria-label={`Include likeness reference for ${ref.person_name}`}
                        data-testid={`likeness-ref-checkbox-${ref.face_id}`}
                        checked={checked}
                        disabled={!attachLikenessRefs || Boolean(approval) || submitting}
                        onChange={(e) => {
                          const isOn = e.target.checked;
                          setSelectedRefFaceIds((prev) =>
                            isOn
                              ? prev.includes(ref.face_id)
                                ? prev
                                : [...prev, ref.face_id]
                              : prev.filter((id) => id !== ref.face_id),
                          );
                        }}
                        className="accent-[var(--mm-accent)] shrink-0"
                      />
                      <div className="w-10 h-10 rounded-full overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] shrink-0">
                        {ref.crop_url ? (
                          <img
                            src={ref.crop_url}
                            alt={ref.person_name}
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <div className="w-full h-full flex items-center justify-center text-[9px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            #{ref.face_id}
                          </div>
                        )}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className="font-medium text-[var(--mm-fg)] truncate">
                            {ref.person_name}
                          </span>
                          {ref.captured_year && (
                            <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                              {ref.captured_year}
                            </span>
                          )}
                        </div>
                        {ref.reason && (
                          <div className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                            {ref.reason}
                          </div>
                        )}
                      </div>
                    </label>
                  );
                })}
              </div>

              <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                Selected local face crops help Nano Banana 3 preserve exact likeness — never stored
                or trained on.
              </p>
            </div>
          )}

          {/* Token & Cost Breakdown */}
          {loading ? (
            <div className="py-4 text-center text-[var(--mm-fg-muted)]">
              Estimating cost…
            </div>
          ) : estimate ? (
            <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius space-y-2.5">
              <div className="grid grid-cols-3 gap-2 font-mono-tabular text-center">
                <div className="p-2 bg-[var(--mm-bg-elevated)] rounded">
                  <div className="text-[9px] text-[var(--mm-fg-muted)]">EST. USAGE</div>
                  <div className="text-xs font-semibold">
                    {estimate.estimated_input_tokens.toLocaleString()} in /{' '}
                    {estimate.estimated_output_tokens.toLocaleString()} out
                  </div>
                </div>
                <div className="p-2 bg-[var(--mm-bg-elevated)] rounded">
                  <div className="text-[9px] text-[var(--mm-fg-muted)]">EST. COST</div>
                  <div
                    data-testid="cloud-estimated-cost"
                    className="text-xs font-semibold text-[var(--mm-accent)]"
                  >
                    ${estimate.estimated_cost_usd.toFixed(4)}
                  </div>
                </div>
                <div className="p-2 bg-[var(--mm-bg-elevated)] rounded">
                  <div className="text-[9px] text-[var(--mm-fg-muted)]">MONTHLY SPEND</div>
                  <div className="text-xs font-semibold">
                    ${estimate.monthly_spent_usd.toFixed(2)} / $
                    {estimate.monthly_budget_usd.toFixed(2)}
                  </div>
                </div>
              </div>

              {/* Monthly Budget Progress Bar */}
              <div className="space-y-1">
                <div className="h-1.5 w-full rounded-full bg-[var(--mm-bg-elevated)] overflow-hidden">
                  <div
                    className="h-full transition-all"
                    style={{
                      width: `${budgetPct}%`,
                      backgroundColor: estimate.would_exceed_budget
                        ? 'var(--mm-danger)'
                        : 'var(--mm-accent)',
                    }}
                  />
                </div>
                <div className="flex items-center justify-between text-[10px] text-[var(--mm-fg-muted)] gap-2">
                  <span data-testid="cloud-estimate-pricing-note" className="truncate">
                    {formatEstimateFooterNote(providerDisplay, estimate.pricing_note)}
                  </span>
                  <span className="font-mono-tabular shrink-0">
                    Remaining: ${estimate.remaining_budget_usd.toFixed(2)}
                  </span>
                </div>
              </div>
            </div>
          ) : null}

          {noUntaggedMatch && !blockedReason && (
            <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 text-[var(--mm-fg-muted)] mm-radius">
              No untagged photos remain for this selection.
            </div>
          )}

          {/* Blocking Guardrail Warning */}
          {blockedReason && (
            <div
              data-testid="cloud-blocked-warning"
              className="flex items-start gap-2 p-3 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
            >
              {estimate?.offline_mode ? (
                <WifiOff className="w-4 h-4 shrink-0 mt-0.5" />
              ) : !estimate?.api_key_configured ? (
                <KeyRound className="w-4 h-4 shrink-0 mt-0.5" />
              ) : (
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              )}
              <span>{blockedReason}</span>
            </div>
          )}

          {conflictNotice && (
            <div
              data-testid="cloud-conflict-notice"
              className="flex items-start gap-2 p-3 border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius"
            >
              <Info className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{conflictNotice}</span>
            </div>
          )}

          {error && (
            <div className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
              {error}
            </div>
          )}

          {approval && (
            <div
              data-testid="cloud-approval-success"
              className="flex items-center gap-2 p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius"
            >
              <CheckCircle2 className="w-4 h-4 shrink-0" />
              <span>
                {approval.variant_url
                  ? `Synthesized Best Photo ready (#${approval.approval_id}) — saved as a new version while originals stay untouched.`
                  : isBulkTagOp && approval.enqueued_count !== undefined
                    ? `Queued ${approval.enqueued_count.toLocaleString()} photos for parallel Cloud AI tagging (#${approval.approval_id}). Local AI will skip photos completed by Cloud AI.`
                    : `Approved (#${approval.approval_id}) — ${formatCloudStatus(approval.status)}. Expires automatically in 30 minutes if unused.`}
              </span>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex items-center justify-between gap-2">
          <div className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-fg-muted)]">
            <DollarSign className="w-3.5 h-3.5" />
            <span>Only runs with your approval · recorded in usage log</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              {approval ? 'Done' : 'Cancel'}
            </button>
            {!approval && (
              <button
                type="button"
                disabled={!canConfirm}
                onClick={() => void handleConfirm()}
                className="inline-flex items-center gap-1.5 px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
              >
                <Sparkles className="w-3.5 h-3.5" />
                <span>
                  {submitting
                    ? isSynthesizeOp
                      ? 'Synthesizing Best Photo…'
                      : isBulkTagOp
                        ? 'Queueing Photos…'
                        : 'Approving…'
                    : isBulkTagOp
                      ? `Approve & Queue ${queuedBatchCount.toLocaleString()} Photos`
                      : 'Approve & Send to Cloud'}
                </span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
