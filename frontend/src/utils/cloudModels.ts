import type { CloudModelOption, CloudProvider } from '../api/types';
import { formatCloudModelName } from './labels';

const CLOUD_MODELS_CACHE = new Map<CloudProvider, CloudModelOption[]>();

export function getCachedCloudModels(provider: CloudProvider): CloudModelOption[] | undefined {
  return CLOUD_MODELS_CACHE.get(provider);
}

export function setCachedCloudModels(provider: CloudProvider, models: CloudModelOption[]): void {
  CLOUD_MODELS_CACHE.set(provider, models);
}

export function clearCloudModelsCache(provider?: CloudProvider): void {
  if (provider) {
    CLOUD_MODELS_CACHE.delete(provider);
  } else {
    CLOUD_MODELS_CACHE.clear();
  }
}

export function filterVisionModels(
  provider: CloudProvider,
  models: CloudModelOption[],
): CloudModelOption[] {
  if (provider === 'gemini') {
    return models.filter((m) => m.supports_vision && !m.supports_image_gen);
  }
  const visionOnly = models.filter((m) => m.supports_vision);
  return visionOnly.length > 0 ? visionOnly : models;
}

function extractVersionScore(idLower: string): number {
  const match = idLower.match(/(?:qwen|gemini|gpt-|claude-|llama-|grok-|gemma-?)(\d+(?:\.\d+)?)/);
  if (!match?.[1]) return 0;
  const parsed = Number.parseFloat(match[1]);
  return Number.isFinite(parsed) ? parsed : 0;
}

function scoreStrongModel(modelId: string): number {
  const lower = modelId.toLowerCase();
  let score = 0;

  if (/\bmax\b|[-_/]max(?:[-_/]|$)/.test(lower)) {
    score += 600;
  } else if (/\b(?:pro|opus|ultra|sonnet|flagship|large)\b|[-_/]pro(?:[-_/]|$)/.test(lower)) {
    score += 500;
  } else if (/\bplus\b|[-_/]plus(?:[-_/]|$)/.test(lower)) {
    score += 400;
  } else if (/\b(?:405b|235b|120b|90b|72b|70b)\b/.test(lower)) {
    score += 350;
  } else if (/\b(?:32b|30b|27b|24b)\b/.test(lower)) {
    score += 310;
  } else if (/gpt-5|gpt-4\.1(?![-._]?(?:mini|nano))/.test(lower)) {
    score += 320;
  } else if (/gpt-4o(?![-._]?mini)|\bo[134]\b/.test(lower)) {
    score += 300;
  } else if (/[-_/]carbon(?:[-_/]|$)/.test(lower)) {
    score += 580;
  } else if (/[-_/]neon(?:[-_/]|$)/.test(lower)) {
    score += 520;
  }

  if (/\b(?:flash|mini|nano|lite|tiny|fast|haiku)\b|[-_/](?:flash|mini|nano|lite)(?:[-_/]|$)/.test(lower)) {
    score -= 220;
  }

  score += extractVersionScore(lower) * 10;
  return score;
}

function scoreFastModel(modelId: string): number {
  const lower = modelId.toLowerCase();
  let score = 0;

  if (/\b(?:flash|nano|lite|mini|fast|haiku|tiny)\b|[-_/](?:flash|mini|nano|lite)(?:[-_/]|$)/.test(lower)) {
    score += 400;
  }
  if (/\b(?:4b|7b|8b|9b|11b|12b)\b/.test(lower)) {
    score += 200;
  }
  if (/\b(?:max|pro|opus|ultra|72b|70b|90b|405b)\b|[-_/](?:max|pro)(?:[-_/]|$)/.test(lower)) {
    score -= 250;
  }

  score += extractVersionScore(lower) * 10;
  return score;
}

export function detectFastestVisionModel(models: CloudModelOption[]): string | null {
  const first = models[0];
  if (!first) return null;
  let best = first;
  let bestScore = scoreFastModel(best.id);
  for (let i = 1; i < models.length; i += 1) {
    const candidate = models[i];
    if (!candidate) continue;
    const s = scoreFastModel(candidate.id);
    if (s > bestScore) {
      best = candidate;
      bestScore = s;
    }
  }
  return best.id;
}

export function detectStrongestVisionModel(
  models: CloudModelOption[],
  excludeModelId?: string,
): string | null {
  const excludeLower = (excludeModelId ?? '').trim().toLowerCase();
  const candidates = excludeLower
    ? models.filter((m) => m.id.trim().toLowerCase() !== excludeLower)
    : models;
  const first = candidates[0];
  if (!first) return null;

  let best = first;
  let bestScore = scoreStrongModel(best.id);
  for (let i = 1; i < candidates.length; i += 1) {
    const candidate = candidates[i];
    if (!candidate) continue;
    const s = scoreStrongModel(candidate.id);
    if (s > bestScore) {
      best = candidate;
      bestScore = s;
    }
  }
  return best.id;
}

export interface ProviderTierPresets {
  fastModel: string;
  strongModel: string | null;
}

export function resolveProviderTierPresets(params: {
  provider: CloudProvider;
  defaultTagModel: string;
  defaultReasoningModel: string;
  openAiCompatModel: string;
  openAiCompatReasoningModel: string;
  anthropicModel?: string;
  anthropicReasoningModel?: string;
  visionModels: CloudModelOption[];
}): ProviderTierPresets {
  const {
    provider,
    defaultTagModel,
    defaultReasoningModel,
    openAiCompatModel,
    openAiCompatReasoningModel,
    anthropicModel = '',
    anthropicReasoningModel = '',
    visionModels,
  } = params;

  if (provider === 'gemini') {
    return {
      fastModel: defaultTagModel.trim() || 'gemini-3.8-flash',
      strongModel: defaultReasoningModel.trim() || 'gemini-4-neon',
    };
  }

  if (provider === 'anthropic') {
    const fastModel =
      anthropicModel.trim() || detectFastestVisionModel(visionModels) || 'claude-haiku-4-5';
    const strongModel =
      anthropicReasoningModel.trim() ||
      detectStrongestVisionModel(visionModels, fastModel) ||
      'claude-sonnet-4-6';
    return { fastModel, strongModel };
  }

  const configuredFast = openAiCompatModel.trim();
  const fastModel =
    configuredFast || detectFastestVisionModel(visionModels) || 'gpt-4.1-mini';
  const configuredStrong = openAiCompatReasoningModel.trim();
  const strongModel =
    configuredStrong || detectStrongestVisionModel(visionModels, fastModel);

  return { fastModel, strongModel };
}

export function formatCloudModelOptionLabel(
  provider: CloudProvider,
  model: CloudModelOption,
): string {
  if (provider === 'gemini') {
    const formatted = formatCloudModelName(model.id);
    if (formatted !== model.id) return formatted;
    if (model.display_name && model.display_name !== model.id) {
      return `${model.display_name} (${model.id})`;
    }
    return model.id;
  }
  if (model.display_name && model.display_name !== model.id) {
    return `${model.display_name} (${model.id})`;
  }
  return model.id;
}
