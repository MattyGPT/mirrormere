import { memo, useCallback, useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cloud,
  Cpu,
  DatabaseBackup,
  Download,
  ExternalLink,
  FolderOpen,
  FolderTree,
  Gauge,
  Globe,
  Heart,
  Info,
  KeyRound,
  Mail,
  Palette,
  Plus,
  RefreshCw,
  Server,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Thermometer,
  Trash2,
  Upload,
  WifiOff,
  X,
  Zap,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  sharingApi,
  type ShareDestination,
  type ShareEdgeStatus,
} from '../api/sharing';
import type {
  BackupResultOut,
  CloudModelOption,
  CloudProvider,
  CloudSpendSummaryResponse,
  GeoNamesStatusResponse,
  Library,
  LocalAiProbeResponse,
  SettingsExportPayload,
  SettingsResponse,
  VerifyHealthOut,
} from '../api/types';
import { FolderPickerModal, deriveFolderName } from '../components/FolderPickerModal';
import { ModelsManagerPanel } from '../components/ModelsManagerPanel';
import { SecuritySettingsPanel } from '../components/SecuritySettingsPanel';
import { type ThemeMode, useTheme } from '../theme/ThemeProvider';
import {
  filterVisionModels,
  formatCloudModelOptionLabel,
  setCachedCloudModels,
} from '../utils/cloudModels';
import {
  formatCloudModelName,
  formatCloudOperation,
  formatCloudStatus,
  formatPerfProfile,
  formatThemeSource,
  formatVlmPolicy,
  formatXmpMode,
} from '../utils/labels';

export interface SettingsViewProps {
  open?: boolean;
  initialTab?: number | string;
  libraries: Library[];
  onClose?: () => void;
  onLibrariesChanged: () => Promise<void> | void;
  onSettingsChanged: (settings: Record<string, string>, version: number) => void;
  onSecretsChanged?: (secrets: SettingsResponse['secrets']) => void;
  asPage?: boolean;
  fullRoute?: boolean;
  appVersion?: string;
}

const SLIDER_DEBOUNCE_MS = 250;

const TABS = [
  { id: 0, slug: 'libraries', label: 'Libraries', srSuffix: ' & Storage', icon: FolderOpen },
  { id: 1, slug: 'local-ai', label: 'Local AI Models', srSuffix: '', icon: Cpu },
  { id: 2, slug: 'cloud', label: 'Cloud Providers', srSuffix: ' — Cloud AI & Privacy', icon: Cloud },
  { id: 3, slug: 'faces', label: 'Faces & Location', srSuffix: '', icon: Globe },
  { id: 4, slug: 'performance', label: 'Performance & Thermals', srSuffix: '', icon: Gauge },
  { id: 5, slug: 'privacy-ops', label: 'Privacy & Ops', srSuffix: ' — Appearance & Data', icon: Palette },
  { id: 6, slug: 'remote-edge', label: 'Remote & Edge Sync', srSuffix: ' — Remote & Security', icon: ShieldCheck },
  { id: 7, slug: 'about', label: 'About', srSuffix: ' Mirrormere', icon: Info },
] as const;

function resolveSettingsTab(tab?: number | string): number {
  if (typeof tab === 'number' && Number.isInteger(tab) && tab >= 0 && tab < TABS.length) {
    return tab;
  }
  if (typeof tab === 'string') {
    const normalized = tab
      .trim()
      .toLowerCase()
      .replace(/[\s&-]+/g, '_')
      .replace(/_+/g, '_');
    const numeric = Number.parseInt(normalized, 10);
    if (!Number.isNaN(numeric) && numeric >= 0 && numeric < TABS.length) {
      return numeric;
    }
    switch (normalized) {
      case 'libraries':
      case 'storage':
      case 'libraries_storage':
        return 0;
      case 'local_ai':
      case 'local_ai_models':
      case 'models':
      case 'ai_models':
        return 1;
      case 'cloud':
      case 'cloud_providers':
      case 'cloud_ai':
      case 'cloud_ai_privacy':
        return 2;
      case 'faces':
      case 'faces_location':
      case 'location':
      case 'people':
        return 3;
      case 'performance':
      case 'thermal':
      case 'thermals':
      case 'performance_thermals':
      case 'hardware':
        return 4;
      case 'privacy_ops':
      case 'privacy':
      case 'ops':
      case 'appearance':
      case 'appearance_data':
      case 'backup':
        return 5;
      case 'remote':
      case 'remote_edge_sync':
      case 'remote_edge':
      case 'edge':
      case 'edge_sync':
      case 's3':
      case 'security':
      case 'remote_security':
        return 6;
      case 'about':
      case 'about_mirrormere':
      case 'credits':
      case 'license':
        return 7;
      default:
        return 0;
    }
  }
  return 0;
}

const REASONING_MODEL_PRESETS = ['gemini-4-neon', 'gemini-4-carbon', 'gemini-3.8-flash'];
const TAG_MODEL_PRESETS = ['gemini-3.8-flash', 'gemini-4-neon', 'gemini-4-carbon'];
const IMAGE_MODEL_PRESETS = ['gemini-nano-banana-3', 'gemini-3-pro-image'];
const OPENAI_COMPAT_PRESETS = [
  { id: 'openai', label: 'OpenAI', baseUrl: 'https://api.openai.com/v1' },
  { id: 'openrouter', label: 'OpenRouter', baseUrl: 'https://openrouter.ai/api/v1' },
  { id: 'groq', label: 'Groq', baseUrl: 'https://api.groq.com/openai/v1' },
  { id: 'together', label: 'Together', baseUrl: 'https://api.together.xyz/v1' },
] as const;

function boolSetting(settings: Record<string, string>, key: string, fallback: boolean): boolean {
  const raw = settings[key];
  if (raw === undefined) return fallback;
  return raw === 'true' || raw === '1';
}

function strSetting(settings: Record<string, string>, key: string, fallback: string): string {
  const raw = settings[key];
  if (raw === undefined || raw === '') return fallback;
  return raw;
}

export const SettingsView = memo(function SettingsView({
  open,
  initialTab = 0,
  libraries,
  onClose,
  onLibrariesChanged,
  onSettingsChanged,
  onSecretsChanged,
  asPage = false,
  fullRoute = false,
  appVersion,
}: SettingsViewProps) {
  const isFullPage = Boolean(asPage || fullRoute);
  const displayVersion = appVersion?.trim()
    ? appVersion.trim().startsWith('v')
      ? appVersion.trim()
      : `v${appVersion.trim()}`
    : 'v5';
  const isVisible = isFullPage ? (open ?? true) : Boolean(open);
  const { theme, mode, activeTokens, setThemeMode } = useTheme();
  const [activeTab, setActiveTab] = useState<number>(() => resolveSettingsTab(initialTab));
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [geoStatus, setGeoStatus] = useState<GeoNamesStatusResponse | null>(null);
  const [probeResult, setProbeResult] = useState<LocalAiProbeResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [probing, setProbing] = useState(false);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  // Debounced slider local drafts & timers
  const [sliderDrafts, setSliderDrafts] = useState<Record<string, string>>({});
  const sliderTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  // Tab 1: Add library form + visual folder picker + in-place XMP gate
  const [newLibName, setNewLibName] = useState('');
  const [newLibPath, setNewLibPath] = useState('');
  const [pickingFolder, setPickingFolder] = useState(false);
  const [folderPickerOpen, setFolderPickerOpen] = useState(false);
  const [confirmInPlaceXmp, setConfirmInPlaceXmp] = useState(false);

  // Tab 2: Local AI URL draft + auto-probe guard
  const [llamaUrlDraft, setLlamaUrlDraft] = useState('http://127.0.0.1:1234');
  const [autoProbing, setAutoProbing] = useState(false);
  const autoProbedLocalAiRef = useRef(false);

  // Tab 3: Write-only Cloud API key inputs (never pre-populated from API!) + Cloud Ledger + Refreshed Models
  const [apiKeyDraft, setApiKeyDraft] = useState('');
  const [openaiApiKeyDraft, setOpenaiApiKeyDraft] = useState('');
  const [anthropicApiKeyDraft, setAnthropicApiKeyDraft] = useState('');
  const [openaiBaseUrlDraft, setOpenaiBaseUrlDraft] = useState('https://api.openai.com/v1');
  const [openaiModelDraft, setOpenaiModelDraft] = useState('gpt-4.1-mini');
  const [openaiReasoningModelDraft, setOpenaiReasoningModelDraft] = useState('');
  const [anthropicModelDraft, setAnthropicModelDraft] = useState('claude-haiku-4-5');
  const [anthropicReasoningModelDraft, setAnthropicReasoningModelDraft] =
    useState('claude-sonnet-4-6');
  const [openaiInputPriceDraft, setOpenaiInputPriceDraft] = useState('');
  const [openaiOutputPriceDraft, setOpenaiOutputPriceDraft] = useState('');
  const [budgetDraft, setBudgetDraft] = useState('10.0');
  const [cloudLedger, setCloudLedger] = useState<CloudSpendSummaryResponse | null>(null);
  const [cloudModels, setCloudModels] = useState<CloudModelOption[]>([]);
  const [openaiModels, setOpenaiModels] = useState<CloudModelOption[]>([]);
  const [anthropicModels, setAnthropicModels] = useState<CloudModelOption[]>([]);
  const [testingKey, setTestingKey] = useState(false);
  const [testingOpenAiKey, setTestingOpenAiKey] = useState(false);
  const [testingAnthropicKey, setTestingAnthropicKey] = useState(false);
  const [refreshingCloudModels, setRefreshingCloudModels] = useState(false);
  const [refreshingOpenAiModels, setRefreshingOpenAiModels] = useState(false);
  const [refreshingAnthropicModels, setRefreshingAnthropicModels] = useState(false);

  // Tab 6: Ops Backup, Health & Non-Secret Settings Transfer
  const [backupResult, setBackupResult] = useState<BackupResultOut | null>(null);
  const [verifyResult, setVerifyResult] = useState<VerifyHealthOut | null>(null);
  const [exportedSettings, setExportedSettings] = useState<SettingsExportPayload | null>(null);
  const [importJsonDraft, setImportJsonDraft] = useState('');
  const [importPanelOpen, setImportPanelOpen] = useState(false);

  // Tab 7: Remote & Edge Sync (S3/R2 Share Destinations + OCI Edge status)
  const [shareDestinations, setShareDestinations] = useState<ShareDestination[]>([]);
  const [shareDestinationsLoading, setShareDestinationsLoading] = useState(false);
  const [edgeStatus, setEdgeStatus] = useState<ShareEdgeStatus | null>(null);
  const [showAddShareDest, setShowAddShareDest] = useState(false);
  const [destName, setDestName] = useState('');
  const [destBucket, setDestBucket] = useState('');
  const [destEndpointUrl, setDestEndpointUrl] = useState('');
  const [destPublicBaseUrl, setDestPublicBaseUrl] = useState('');
  const [destRegion, setDestRegion] = useState('auto');
  const [destAccessKeyId, setDestAccessKeyId] = useState('');
  const [destSecretKey, setDestSecretKey] = useState('');
  const [destSaving, setDestSaving] = useState(false);

  useEffect(() => {
    if (isVisible) {
      setActiveTab(resolveSettingsTab(initialTab));
    }
  }, [isVisible, initialTab]);

  useEffect(() => {
    return () => {
      for (const timer of Object.values(sliderTimersRef.current)) {
        clearTimeout(timer);
      }
      sliderTimersRef.current = {};
    };
  }, []);

  useEffect(() => {
    if (!isVisible) return;
    let cancelled = false;
    setLoading(true);
    setNotice(null);
    setSliderDrafts({});

    Promise.all([
      apiClient.getSettings(),
      apiClient.getGeoNamesStatus().catch(() => null),
      apiClient.getCloudLedger(50).catch(() => null),
    ])
      .then(([settingsRes, geoRes, ledgerRes]) => {
        if (cancelled) return;
        setData(settingsRes);
        setGeoStatus(geoRes);
        setCloudLedger(ledgerRes);
        setLlamaUrlDraft(
          strSetting(settingsRes.settings, 'llama_base_url', 'http://127.0.0.1:1234'),
        );
        setBudgetDraft(
          strSetting(settingsRes.settings, 'cloud_monthly_budget_usd', '10.0'),
        );
        setOpenaiBaseUrlDraft(
          strSetting(settingsRes.settings, 'openai_compat_base_url', 'https://api.openai.com/v1'),
        );
        setOpenaiModelDraft(
          strSetting(settingsRes.settings, 'openai_compat_model', 'gpt-4.1-mini'),
        );
        setOpenaiReasoningModelDraft(
          (settingsRes.settings.openai_compat_reasoning_model ?? '').trim(),
        );
        setAnthropicModelDraft(
          strSetting(settingsRes.settings, 'anthropic_model', 'claude-haiku-4-5'),
        );
        setAnthropicReasoningModelDraft(
          strSetting(settingsRes.settings, 'anthropic_reasoning_model', 'claude-sonnet-4-6'),
        );
        setOpenaiInputPriceDraft(settingsRes.settings.openai_compat_input_price_per_m ?? '');
        setOpenaiOutputPriceDraft(settingsRes.settings.openai_compat_output_price_per_m ?? '');
      })
      .catch((err) => {
        if (!cancelled) {
          setNotice({ tone: 'err', text: `Failed to load settings: ${String(err)}` });
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [isVisible]);

  // Auto-probe llama-server once when opening the Local AI tab so loaded/selected status appears immediately.
  // Depend on stable primitives (hasSettingsData, loadedLlamaBaseUrl) instead of the `data` object so
  // React StrictMode double-invocations or mid-flight settings patches never drop the probe result.
  const hasSettingsData = data !== null;
  const loadedLlamaBaseUrl = data
    ? strSetting(data.settings, 'llama_base_url', 'http://127.0.0.1:1234').trim()
    : '';

  useEffect(() => {
    if (!isVisible) {
      autoProbedLocalAiRef.current = false;
      setAutoProbing(false);
      return;
    }
    if (activeTab !== 1 || !hasSettingsData || autoProbedLocalAiRef.current) return;
    let cancelled = false;
    setAutoProbing(true);
    apiClient
      .probeLocalAi(loadedLlamaBaseUrl || undefined)
      .then((res) => {
        if (!cancelled) {
          autoProbedLocalAiRef.current = true;
          setProbeResult(res);
        }
      })
      .catch(() => {
        // Silent on auto-probe; explicit "Test & Refresh Models" reports errors
      })
      .finally(() => {
        if (!cancelled) {
          setAutoProbing(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isVisible, activeTab, hasSettingsData, loadedLlamaBaseUrl]);

  // Load S3/R2 share destinations & edge status when Remote & Edge Sync tab is open
  useEffect(() => {
    if (!isVisible || activeTab !== 6) return;
    let cancelled = false;
    setShareDestinationsLoading(true);
    Promise.all([
      sharingApi.listShareDestinations().catch(() => null),
      sharingApi.getShareEdgeStatus().catch(() => null),
    ])
      .then(([destRes, edgeRes]) => {
        if (cancelled) return;
        const s3List = (destRes?.destinations ?? []).filter((d) => d.provider === 's3_r2');
        setShareDestinations(s3List);
        if (edgeRes && typeof edgeRes.public_origin === 'string') {
          setEdgeStatus(edgeRes);
        }
      })
      .finally(() => {
        if (!cancelled) setShareDestinationsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isVisible, activeTab]);

  const applySelectedLibraryFolder = useCallback(
    (selectedPath: string, suggestedName?: string | null) => {
      setNewLibPath(selectedPath);
      setNewLibName((prev) => {
        if (prev.trim()) return prev;
        return suggestedName?.trim() || deriveFolderName(selectedPath) || '';
      });
    },
    [],
  );

  const handleFolderPickerSelect = useCallback(
    (selectedPath: string, suggestedName?: string | null) => {
      applySelectedLibraryFolder(selectedPath, suggestedName);
      setFolderPickerOpen(false);
    },
    [applySelectedLibraryFolder],
  );

  const handleFolderPickerClose = useCallback(() => {
    setFolderPickerOpen(false);
  }, []);

  if (!isVisible) return null;

  const settings = { ...(data?.settings ?? {}), ...sliderDrafts };

  const showNotice = (tone: 'ok' | 'err', text: string) => {
    setNotice({ tone, text });
  };

  const patchSettings = async (updates: Record<string, string>, successMessage?: string) => {
    setSavingKey(Object.keys(updates).join(','));
    try {
      const res = await apiClient.patchSettings(updates);
      setData((prev) =>
        prev
          ? {
              ...prev,
              settings_version: res.settings_version,
              settings: { ...prev.settings, ...res.settings },
            }
          : prev,
      );
      onSettingsChanged(res.settings, res.settings_version);
      if (successMessage) showNotice('ok', successMessage);
    } catch (err) {
      showNotice('err', `Update failed: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const scheduleSliderPatch = (key: string, value: string, successMessage?: string) => {
    setSliderDrafts((prev) => ({ ...prev, [key]: value }));
    const existing = sliderTimersRef.current[key];
    if (existing !== undefined) {
      clearTimeout(existing);
    }
    sliderTimersRef.current[key] = setTimeout(() => {
      delete sliderTimersRef.current[key];
      void patchSettings({ [key]: value }, successMessage).finally(() => {
        setSliderDrafts((prev) => {
          if (prev[key] !== value) return prev;
          const next = { ...prev };
          delete next[key];
          return next;
        });
      });
    }, SLIDER_DEBOUNCE_MS);
  };

  const handleSaveShareDestination = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!destName.trim() || !destEndpointUrl.trim() || !destBucket.trim()) {
      showNotice('err', 'Destination name, endpoint URL, and bucket are required.');
      return;
    }
    setDestSaving(true);
    try {
      const created = await sharingApi.createShareDestination({
        name: destName.trim(),
        provider: 's3_r2',
        config: {
          endpoint_url: destEndpointUrl.trim(),
          bucket: destBucket.trim(),
          region: destRegion.trim() || 'auto',
          public_base_url: destPublicBaseUrl.trim() || undefined,
          access_key_id: destAccessKeyId.trim() || undefined,
          secret_access_key: destSecretKey.trim() || undefined,
        },
      });
      setShareDestinations((prev) => [...prev, created]);
      setShowAddShareDest(false);
      setDestName('');
      setDestBucket('');
      setDestEndpointUrl('');
      setDestPublicBaseUrl('');
      setDestRegion('auto');
      setDestAccessKeyId('');
      setDestSecretKey('');
      showNotice('ok', `Saved S3 / R2 destination "${created.name}"`);
    } catch (err) {
      showNotice('err', `Could not save S3 / R2 destination: ${String(err)}`);
    } finally {
      setDestSaving(false);
    }
  };

  const handleDeleteShareDestination = async (dest: ShareDestination) => {
    setSavingKey(`del-s3-${dest.id}`);
    try {
      await sharingApi.deleteShareDestination(dest.id);
      setShareDestinations((prev) => prev.filter((d) => d.id !== dest.id));
      showNotice('ok', `Deleted S3 / R2 destination "${dest.name}"`);
    } catch (err) {
      showNotice('err', `Could not delete destination: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleBrowseLibraryFolder = async () => {
    setPickingFolder(true);
    try {
      const res = await apiClient.pickDirectory({
        title: 'Choose Photo Library Folder',
        initial_path: newLibPath.trim() || undefined,
      });
      if (res.status === 'selected' && res.path) {
        applySelectedLibraryFolder(res.path, res.suggested_name);
      } else if (res.status === 'unavailable') {
        setFolderPickerOpen(true);
      }
    } catch {
      // Seamless fallback to in-app directory browser on any native picker error
      setFolderPickerOpen(true);
    } finally {
      setPickingFolder(false);
    }
  };

  const handleAddLibrary = async (e: React.FormEvent) => {
    e.preventDefault();
    const root_path = newLibPath.trim();
    if (!root_path) return;
    const name = newLibName.trim() || root_path.split('/').filter(Boolean).pop() || 'Photos';
    setSavingKey('add-lib');
    try {
      await apiClient.createLibrary({ name, root_path });
      setNewLibName('');
      setNewLibPath('');
      await onLibrariesChanged();
      showNotice('ok', `Added folder "${name}" (read-only)`);
    } catch (err) {
      showNotice('err', `Could not add folder: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleDeleteLibrary = async (id: number, name: string) => {
    setSavingKey(`del-${id}`);
    try {
      await apiClient.deleteLibrary(id);
      await onLibrariesChanged();
      showNotice('ok', `Removed "${name}" from Mirrormere (your original files were not touched)`);
    } catch (err) {
      showNotice('err', `Could not remove folder: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleScanLibrary = async (id: number, name: string) => {
    setSavingKey(`scan-${id}`);
    try {
      await apiClient.scanLibrary(id);
      showNotice('ok', `Started scanning "${name}" for photos`);
    } catch (err) {
      showNotice('err', `Scan failed: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleProbeLlama = async () => {
    setProbing(true);
    try {
      const res = await apiClient.probeLocalAi(llamaUrlDraft.trim() || undefined);
      setProbeResult(res);
      if (res.reachable) {
        showNotice('ok', `Connected to local AI server (${res.models.length} models found)`);
      } else {
        showNotice('err', res.error || 'Local AI server (llama-server) is unreachable');
      }
    } catch (err) {
      showNotice('err', `Connection test failed: ${String(err)}`);
    } finally {
      setProbing(false);
    }
  };

  const handleOvernightPreset = async () => {
    await patchSettings(
      {
        vlm_backfill_policy: 'fast_overnight',
        vlm_backfill_model: 'qwen/qwen3.5-4b',
        vlm_allow_model_swap: 'true',
      },
      'Applied — Local AI tagging active (Qwen 3.5 4B overnight preset)',
    );
  };

  const handleSaveGeminiKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = apiKeyDraft.trim();
    if (!key) return;
    setSavingKey('gemini-key');
    try {
      const status = await apiClient.setGeminiApiKey(key);
      // Immediately clear plaintext draft from component state
      setApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, gemini_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'Gemini API key saved securely on this computer');
    } catch (err) {
      showNotice('err', `Failed to save API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleClearGeminiKey = async () => {
    setSavingKey('gemini-key-del');
    try {
      const status = await apiClient.deleteGeminiApiKey();
      setApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, gemini_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'Gemini API key cleared');
    } catch (err) {
      showNotice('err', `Failed to clear API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleSaveOpenAiKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = openaiApiKeyDraft.trim();
    if (!key) return;
    setSavingKey('openai-key');
    try {
      const status = await apiClient.setOpenAiCompatApiKey(key);
      // Immediately clear plaintext draft from component state
      setOpenaiApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, openai_compat_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'OpenAI-Compatible API key saved securely on this computer');
    } catch (err) {
      showNotice('err', `Failed to save API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleClearOpenAiKey = async () => {
    setSavingKey('openai-key-del');
    try {
      const status = await apiClient.deleteOpenAiCompatApiKey();
      setOpenaiApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, openai_compat_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'OpenAI-Compatible API key cleared');
    } catch (err) {
      showNotice('err', `Failed to clear API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleSaveAnthropicKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = anthropicApiKeyDraft.trim();
    if (!key) return;
    setSavingKey('anthropic-key');
    try {
      const status = await apiClient.setAnthropicApiKey(key);
      setAnthropicApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, anthropic_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'Anthropic Claude API key saved securely on this computer');
    } catch (err) {
      showNotice('err', `Failed to save API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleClearAnthropicKey = async () => {
    setSavingKey('anthropic-key-del');
    try {
      const status = await apiClient.deleteAnthropicApiKey();
      setAnthropicApiKeyDraft('');
      setData((prev) => {
        if (!prev) return prev;
        const nextSecrets = { ...prev.secrets, anthropic_api_key: status };
        onSecretsChanged?.(nextSecrets);
        return {
          ...prev,
          secrets: nextSecrets,
        };
      });
      showNotice('ok', 'Anthropic Claude API key cleared');
    } catch (err) {
      showNotice('err', `Failed to clear API key: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const offlineMode = boolSetting(settings, 'offline_mode', false);
  const proxyCapGib = Number(strSetting(settings, 'proxy_cache_max_gib', '30')) || 30;
  const xmpPolicy = strSetting(settings, 'xmp_export_default_mode', 'export_bundle');
  const vlmPolicy = strSetting(settings, 'vlm_backfill_policy', 'prefer_loaded_vision');
  const pinnedVlmModel = (settings.vlm_backfill_model ?? '').trim();
  const isPinnedVlmMode =
    vlmPolicy === 'pinned' ||
    vlmPolicy === 'pinned_model' ||
    (vlmPolicy !== 'prefer_loaded_vision' && Boolean(pinnedVlmModel));
  const allowModelSwap = boolSetting(settings, 'vlm_allow_model_swap', false);
  const isOvernightPresetActive =
    vlmPolicy === 'fast_overnight' &&
    pinnedVlmModel === 'qwen/qwen3.5-4b' &&
    allowModelSwap;
  const rawDefaultProvider = strSetting(settings, 'cloud_provider', 'gemini').trim();
  const cloudProvider: CloudProvider =
    rawDefaultProvider === 'openai_compat' || rawDefaultProvider === 'anthropic'
      ? rawDefaultProvider
      : 'gemini';
  const rawTaggingProvider = strSetting(settings, 'cloud_provider_tagging', '').trim();
  const cloudProviderTagging: CloudProvider =
    rawTaggingProvider === 'openai_compat' ||
    rawTaggingProvider === 'anthropic' ||
    rawTaggingProvider === 'gemini'
      ? rawTaggingProvider
      : cloudProvider;
  const rawReasoningProvider = strSetting(settings, 'cloud_provider_reasoning', '').trim();
  const cloudProviderReasoning: CloudProvider =
    rawReasoningProvider === 'openai_compat' ||
    rawReasoningProvider === 'anthropic' ||
    rawReasoningProvider === 'gemini'
      ? rawReasoningProvider
      : cloudProvider;
  const reasoningModel = strSetting(settings, 'cloud_model_reasoning', 'gemini-4-neon');
  const cloudTagModel = strSetting(settings, 'cloud_tag_model', 'gemini-3.8-flash');
  const imageModel = strSetting(settings, 'cloud_model_image', 'gemini-nano-banana-3');
  const effectiveOpenAiModel =
    openaiModelDraft.trim() || strSetting(settings, 'openai_compat_model', 'gpt-4.1-mini');
  const effectiveOpenAiReasoningModel =
    (data
      ? openaiReasoningModelDraft.trim()
      : (settings.openai_compat_reasoning_model ?? '').trim()) || effectiveOpenAiModel;
  const effectiveAnthropicModel =
    anthropicModelDraft.trim() || strSetting(settings, 'anthropic_model', 'claude-haiku-4-5');
  const effectiveAnthropicReasoningModel =
    (data
      ? anthropicReasoningModelDraft.trim()
      : (settings.anthropic_reasoning_model ?? '').trim()) ||
    effectiveAnthropicModel ||
    'claude-sonnet-4-6';
  const effectiveTaggingModelLabel =
    cloudProviderTagging === 'openai_compat'
      ? effectiveOpenAiModel
      : cloudProviderTagging === 'anthropic'
        ? formatCloudModelName(effectiveAnthropicModel)
        : formatCloudModelName(cloudTagModel);
  const effectiveReasoningModelLabel =
    cloudProviderReasoning === 'openai_compat'
      ? effectiveOpenAiReasoningModel
      : cloudProviderReasoning === 'anthropic'
        ? formatCloudModelName(effectiveAnthropicReasoningModel)
        : formatCloudModelName(reasoningModel);
  const openaiVisionModels = filterVisionModels('openai_compat', openaiModels);
  const anthropicVisionModels = filterVisionModels('anthropic', anthropicModels);
  const cloudConcurrency = Math.min(
    16,
    Math.max(1, Number(strSetting(settings, 'cloud_concurrency', '4')) || 4),
  );
  const faceThreads = Number(strSetting(settings, 'face_cpu_threads', '4')) || 4;
  const faceAutoAssign = Number(strSetting(settings, 'face_auto_assign_threshold', '0.62')) || 0.62;
  const faceSuggest = Number(strSetting(settings, 'face_suggest_threshold', '0.52')) || 0.52;
  const faceMinMargin = Number(strSetting(settings, 'face_min_margin', '0.06')) || 0.06;
  const faceDetMinScore = Number(strSetting(settings, 'face_det_min_score', '0.60')) || 0.6;
  const vlmMissingGps = boolSetting(settings, 'vlm_infer_missing_gps', true);
  const ocrEnabled = boolSetting(settings, 'ocr_enabled', true);
  const audioTranscriptionEnabled = boolSetting(settings, 'audio_transcription_enabled', false);
  const petReidEnabled = boolSetting(settings, 'pet_reid_enabled', true);
  const likenessRefsDefault = boolSetting(settings, 'likeness_refs_default', true);
  const mapOnlineTiles = boolSetting(settings, 'map_online_tiles', false);
  const perfProfile = strSetting(settings, 'performance_profile', 'auto');
  const pauseOnBattery = boolSetting(settings, 'pause_on_battery', true);
  const thermalGuardEnabled = boolSetting(settings, 'thermal_guard_enabled', true);
  const thermalMaxCpuGpu = Math.min(
    95,
    Math.max(60, Math.round(Number(strSetting(settings, 'thermal_max_cpu_gpu_c', '85')) || 85)),
  );
  const thermalMaxNvme = Math.min(
    70,
    Math.max(45, Math.round(Number(strSetting(settings, 'thermal_max_nvme_c', '58')) || 58)),
  );
  const vlmCooldownSeconds = (() => {
    const raw = settings.vlm_cooldown_seconds;
    if (raw === undefined || raw === '') return 3.0;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) return 3.0;
    return Math.min(30, Math.max(0, parsed));
  })();
  const omarchySync = boolSetting(settings, 'omarchy_theme_sync', true);
  const secretState = data?.secrets.gemini_api_key ?? { configured: false, hint: null };
  const openaiSecretState = data?.secrets.openai_compat_api_key ?? { configured: false, hint: null };
  const anthropicSecretState = data?.secrets.anthropic_api_key ?? { configured: false, hint: null };
  const hw = data?.hardware_profile;

  const settingsPanelShell = (
    <div
      className={
        isFullPage
          ? 'w-full h-full flex flex-col bg-[var(--mm-bg-elevated)] overflow-hidden isolate [contain:layout_paint]'
          : 'w-full max-w-4xl h-[min(740px,90vh)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden isolate [contain:layout_paint]'
      }
      onClick={isFullPage ? undefined : (e) => e.stopPropagation()}
    >
      {/* Top Header */}
      <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold text-[var(--mm-fg)]">Settings</h2>
          {data && (
            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
              v{data.settings_version}
            </span>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Settings"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-4 h-4" />
          </button>
        )}
      </div>

      {/* Notice Banner */}
      {notice && (
        <div
          className={`shrink-0 px-4 py-2 text-xs border-b flex items-center justify-between ${
            notice.tone === 'ok'
              ? 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
              : 'border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
          }`}
        >
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="opacity-70 hover:opacity-100">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Body: Left Tab Rail + Right Panel */}
      <div className="flex-1 flex min-h-0">
        {/* Sidebar Tabs */}
        <nav
          role="tablist"
          aria-label="Settings sections"
          className="w-56 shrink-0 border-r border-[var(--mm-border)] bg-[var(--mm-bg)]/55 p-2 space-y-1 overflow-y-auto overscroll-contain [contain:layout_paint]"
        >
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-testid={`settings-tab-btn-${tab.slug}`}
                onClick={() => setActiveTab(tab.id)}
                className={`w-full flex items-center gap-2 px-2.5 py-2 text-xs font-medium mm-radius text-left transition-colors ${
                  active
                    ? 'bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)]/60 border border-transparent'
                }`}
              >
                <Icon className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">
                  {tab.label}
                  {tab.srSuffix && <span className="sr-only">{tab.srSuffix}</span>}
                </span>
              </button>
            );
          })}
        </nav>

        {/* Tab Panel Content */}
        <div className="flex-1 overflow-y-auto overscroll-contain [contain:layout_paint] p-5 text-xs space-y-5">
          {loading && !data ? (
            <div className="py-10 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
              Loading settings…
            </div>
          ) : (
            <>
              {/* TAB 1: Libraries & Storage */}
              {activeTab === 0 && (
                <div className="space-y-5" data-testid="settings-tab-libraries">
                  <section className="space-y-3">
                    <div>
                      <h3 className="text-sm font-semibold">Photo Folders &amp; Write Permissions</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Pick a photo folder with Browse (or paste a path). By default, Mirrormere
                        opens folders read-only and keeps previews, catalog data, and non-destructive
                        edits inside Mirrormere&apos;s own app folder. Writing .xmp sidecar files or
                        moving filed Inbox photos into a library is opt-in per folder below — original
                        image files are never modified.
                      </p>
                    </div>

                      <form onSubmit={(e) => void handleAddLibrary(e)} className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="text"
                            value={newLibName}
                            onChange={(e) => setNewLibName(e.target.value)}
                            placeholder="Name (auto-filled)"
                            aria-label="Library name"
                            className="w-36 px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <div className="flex flex-1 min-w-[240px] gap-1.5">
                            <input
                              type="text"
                              value={newLibPath}
                              onChange={(e) => setNewLibPath(e.target.value)}
                              placeholder="Choose a folder or paste path…"
                              aria-label="Library folder path"
                              className="flex-1 min-w-[140px] px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                            />
                            <button
                              type="button"
                              disabled={pickingFolder}
                              onClick={() => void handleBrowseLibraryFolder()}
                              data-testid="library-browse-button"
                              className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-50 mm-radius shrink-0"
                            >
                              <FolderOpen className="w-3.5 h-3.5" />
                              <span>{pickingFolder ? 'Picking…' : 'Browse...'}</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => setFolderPickerOpen(true)}
                              data-testid="library-inapp-browser-button"
                              title="Browse folders inside Mirrormere"
                              className="inline-flex items-center gap-1 px-2 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius shrink-0"
                            >
                              <FolderTree className="w-3.5 h-3.5" />
                              <span className="hidden sm:inline">In-App Browser</span>
                            </button>
                          </div>
                          <button
                            type="submit"
                            disabled={savingKey === 'add-lib' || !newLibPath.trim()}
                            className="px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                          >
                            Add Folder
                          </button>
                        </div>
                      </form>

                      <div className="space-y-2">
                        {libraries.length === 0 ? (
                          <div className="p-3 border border-dashed border-[var(--mm-border)] text-[var(--mm-fg-muted)] mm-radius">
                            No folders added yet. Click <span className="text-[var(--mm-fg)] font-medium">Browse...</span> above to pick a photo folder and begin indexing.
                          </div>
                        ) : (
                          libraries.map((lib) => (
                            <div
                              key={lib.id}
                              className="flex items-center justify-between gap-2 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius"
                            >
                              <div className="min-w-0 flex-1 space-y-1">
                                <div className="flex items-center gap-2 flex-wrap">
                                  <span className="font-semibold text-[var(--mm-fg)]">
                                    {lib.name}
                                  </span>
                                  {lib.allow_in_place_xmp ? (
                                    <span
                                      data-testid={`library-permission-badge-${lib.id}`}
                                      className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]"
                                    >
                                      Sidecar Writes (.xmp) Enabled
                                    </span>
                                  ) : (
                                    <span
                                      data-testid={`library-permission-badge-${lib.id}`}
                                      className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]"
                                    >
                                      Read-Only
                                    </span>
                                  )}
                                  {lib.role === 'inbox' || lib.is_inbox ? (
                                    <span
                                      data-testid={`library-role-badge-${lib.id}`}
                                      className="px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                                    >
                                      INBOX
                                    </span>
                                  ) : (
                                    <span
                                      data-testid={`library-role-badge-${lib.id}`}
                                      className="px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]"
                                    >
                                      MAIN
                                    </span>
                                  )}
                                  {lib.asset_count !== undefined && (
                                    <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                                      {lib.asset_count.toLocaleString()} photos &amp; videos
                                    </span>
                                  )}
                                </div>
                                <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] truncate">
                                  {lib.root_path}
                                </div>
                                <div className="pt-1 space-y-0.5">
                                  <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg)] cursor-pointer">
                                    <input
                                      type="checkbox"
                                      checked={Boolean(lib.allow_in_place_xmp)}
                                      onChange={async (e) => {
                                        const allow = e.target.checked;
                                        setSavingKey(`lib-xmp-${lib.id}`);
                                        try {
                                          await apiClient.updateLibrary(lib.id, {
                                            allow_in_place_xmp: allow,
                                          });
                                          await onLibrariesChanged();
                                          showNotice(
                                            'ok',
                                            allow
                                              ? `Allowed saving .xmp sidecar files next to originals in "${lib.name}" (originals stay untouched)`
                                              : `Turned off saving .xmp files inside "${lib.name}"`,
                                          );
                                        } catch (err) {
                                          showNotice(
                                            'err',
                                            `Could not update library: ${String(err)}`,
                                          );
                                        } finally {
                                          setSavingKey(null);
                                        }
                                      }}
                                      className="accent-[var(--mm-warning)]"
                                    />
                                    <span>Allow saving .xmp edit sidecars next to originals</span>
                                  </label>
                                  <p className="text-[10px] leading-snug text-[var(--mm-fg-muted)] pl-5">
                                    {lib.allow_in_place_xmp
                                      ? 'Opt-in folder writes enabled: Mirrormere may write .xmp edit sidecars (ratings, tags, crops & edits for Lightroom, Darktable, or DxO) alongside photos and move filed Inbox photos into this destination. Original image files are still never modified.'
                                      : 'Read-only browsing mode (default): this folder stays 100% untouched. Turn on only if you want Mirrormere to write .xmp sidecar files next to originals or allow explicit Inbox moves into this folder — original image pixels are never modified.'}
                                  </p>
                                </div>
                                <div className="pt-1 space-y-0.5">
                                  <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg)] cursor-pointer">
                                    <input
                                      type="checkbox"
                                      aria-label={`Mobile / Syncthing Drop-In Folder for ${lib.name}`}
                                      data-testid={`library-inbox-checkbox-${lib.id}`}
                                      checked={Boolean(lib.is_inbox)}
                                      onChange={async (e) => {
                                        const isInbox = e.target.checked;
                                        setSavingKey(`lib-inbox-${lib.id}`);
                                        try {
                                          await apiClient.updateLibrary(lib.id, {
                                            is_inbox: isInbox,
                                          });
                                          await onLibrariesChanged();
                                          showNotice(
                                            'ok',
                                            isInbox
                                              ? `Enabled Mobile / Syncthing Drop-In mode for "${lib.name}"`
                                              : `Disabled Drop-In mode for "${lib.name}"`,
                                          );
                                        } catch (err) {
                                          showNotice(
                                            'err',
                                            `Could not update folder: ${String(err)}`,
                                          );
                                        } finally {
                                          setSavingKey(null);
                                        }
                                      }}
                                      className="accent-[var(--mm-accent)]"
                                    />
                                    <span>Mobile / Syncthing Drop-In Folder</span>
                                  </label>
                                  <p className="text-[10px] leading-snug text-[var(--mm-fg-muted)] pl-5">
                                    Waits for synced files to finish writing and skips temporary
                                    sync files. Files stay in place until you explicitly move or
                                    copy them during Inbox filing.
                                  </p>
                                </div>
                              </div>

                              <div className="flex items-center gap-1.5 shrink-0">
                                <button
                                  type="button"
                                  disabled={savingKey !== null}
                                  onClick={() => void handleScanLibrary(lib.id, lib.name)}
                                  className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                                >
                                  Scan Now
                                </button>
                                <button
                                  type="button"
                                  disabled={savingKey !== null}
                                  onClick={() => void handleDeleteLibrary(lib.id, lib.name)}
                                  aria-label={`Remove ${lib.name}`}
                                  className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                    </section>

                    <section className="space-y-3 pt-4 border-t border-[var(--mm-border)]">
                      <h3 className="text-sm font-semibold">Preview Cache &amp; Editor Export (.xmp)</h3>

                      <div className="flex items-center justify-between gap-4 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
                        <div>
                          <div className="font-medium">Preview Cache Limit</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Temporary fast previews stored outside your photo folders; safely
                            rebuilt anytime.
                          </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <input
                            type="range"
                            min={5}
                            max={120}
                            step={5}
                            value={proxyCapGib}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'proxy_cache_max_gib',
                                e.target.value,
                                `Preview cache limit set to ${e.target.value} GiB`,
                              )
                            }
                            aria-label="Preview cache limit GiB"
                            className="w-28 accent-[var(--mm-accent)]"
                          />
                          <span className="font-mono-tabular w-14 text-right">
                            {proxyCapGib} GiB
                          </span>
                        </div>
                      </div>

                      <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2">
                        <div className="flex items-center justify-between gap-3">
                          <div>
                            <div className="font-medium">Default .xmp Export Behavior</div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Where Mirrormere saves .xmp edit files for Lightroom, Darktable, or
                              DxO. By default, your original photo folders stay 100% untouched.
                            </div>
                          </div>
                          <select
                            aria-label="XMP export policy"
                            value={xmpPolicy}
                            onChange={(e) => {
                              const next = e.target.value;
                              if (next === 'in_place') {
                                setConfirmInPlaceXmp(true);
                              } else {
                                setConfirmInPlaceXmp(false);
                                void patchSettings(
                                  { xmp_export_default_mode: next },
                                  `Default .xmp export set to ${formatXmpMode(next)}`,
                                );
                              }
                            }}
                            className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          >
                            <option value="export_bundle">
                              Export to Separate Folder (Default — keeps originals untouched)
                            </option>
                            <option value="sidecar_tree">
                              Sidecar Files Only (mirrored folder)
                            </option>
                            <option value="in_place">
                              Save Next to Originals (opt-in per folder)
                            </option>
                          </select>
                        </div>

                        {confirmInPlaceXmp && (
                          <div className="p-2.5 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius flex items-center justify-between gap-2">
                            <span className="text-[11px]">
                              Set &ldquo;Save Next to Originals&rdquo; as the default? Your original
                              image files are still never modified, and you must also enable it per
                              photo folder above.
                            </span>
                            <div className="flex gap-1.5 shrink-0">
                              <button
                                type="button"
                                onClick={() => setConfirmInPlaceXmp(false)}
                                className="px-2 py-1 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded"
                              >
                                Cancel
                              </button>
                              <button
                                type="button"
                                onClick={() => {
                                  setConfirmInPlaceXmp(false);
                                  void patchSettings(
                                    { xmp_export_default_mode: 'in_place' },
                                    'Default .xmp export set to Save Next to Originals',
                                  );
                                }}
                                className="px-2 py-1 bg-[var(--mm-warning)] text-[#11121a] font-medium rounded"
                              >
                                Confirm
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    </section>
                  </div>
                )}

                {/* TAB 2: Local AI (llama-server) */}
                {activeTab === 1 && (
                  <div className="space-y-4" data-testid="settings-tab-local-ai">
                    <div>
                      <h3 className="text-sm font-semibold">Local AI (Private, On-Device)</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Connects to your local AI server (llama-server) to describe photos and add
                        searchable tags privately on this computer — gently taking one slot at a
                        time so it won&apos;t slow down your desktop.
                      </p>
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">
                          Local AI Server Address (llama-server)
                        </span>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            value={llamaUrlDraft}
                            onChange={(e) => setLlamaUrlDraft(e.target.value)}
                            aria-label="llama-server URL"
                            className="flex-1 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <button
                            type="button"
                            onClick={() =>
                              void patchSettings(
                                { llama_base_url: llamaUrlDraft.trim() },
                                'Updated local AI server address',
                              )
                            }
                            className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                          >
                            Save Address
                          </button>
                          <button
                            type="button"
                            disabled={probing}
                            onClick={() => void handleProbeLlama()}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                          >
                            <RefreshCw className={`w-3.5 h-3.5 ${probing ? 'animate-spin' : ''}`} />
                            <span>Test &amp; Refresh Models</span>
                          </button>
                        </div>
                      </label>

                      {!probeResult && autoProbing && (
                        <div className="pt-2 border-t border-[var(--mm-border)]/70 text-[11px] text-[var(--mm-fg-muted)]">
                          Checking local AI server for available models…
                        </div>
                      )}

                      {probeResult && (
                        <div className="space-y-2 pt-2 border-t border-[var(--mm-border)]/70">
                          <div className="flex items-center justify-between text-[11px]">
                            <span
                              className={
                                probeResult.reachable
                                  ? 'text-[var(--mm-success)] font-medium'
                                  : 'text-[var(--mm-danger)] font-medium'
                              }
                            >
                              {probeResult.reachable
                                ? `Connected — ${probeResult.models.length} models available`
                                : `Not reachable: ${probeResult.error ?? 'Connection refused'}`}
                            </span>
                          </div>

                          {probeResult.models.length > 0 && (
                            <div
                              data-testid="local-ai-mode-status"
                              className="flex items-center justify-between gap-2 px-2.5 py-2 border border-[var(--mm-border)]/80 bg-[var(--mm-bg-elevated)]/80 mm-radius text-[11px] text-[var(--mm-fg-muted)]"
                            >
                              {isPinnedVlmMode ? (
                                <>
                                  <span>
                                    {vlmPolicy === 'fast_overnight' ? 'Overnight preset:' : 'Pinned model:'}{' '}
                                    <code className="font-mono-tabular text-[var(--mm-accent)] font-medium">
                                      {pinnedVlmModel || '(none selected)'}
                                    </code>
                                    . Click another Vision model to switch, or reset to Auto.
                                  </span>
                                  <button
                                    type="button"
                                    disabled={savingKey !== null}
                                    onClick={() =>
                                      void patchSettings(
                                        {
                                          vlm_backfill_policy: 'prefer_loaded_vision',
                                          vlm_backfill_model: '',
                                        },
                                        'Switched Local AI back to Auto mode (prefer loaded Vision model)',
                                      )
                                    }
                                    className="px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius shrink-0"
                                  >
                                    Use Auto
                                  </button>
                                </>
                              ) : (
                                <span>
                                  Auto mode: automatically uses whichever Vision model is currently
                                  loaded in llama-server (no selection needed). Click any Vision
                                  model below to pin a specific model instead.
                                </span>
                              )}
                            </div>
                          )}

                          {probeResult.models.length > 0 && (
                            <div className="space-y-1">
                              {probeResult.models.map((m) => {
                                const isPinnedSelected =
                                  isPinnedVlmMode && pinnedVlmModel === m.id;
                                if (!m.is_vision) {
                                  return (
                                    <div
                                      key={m.id}
                                      aria-disabled="true"
                                      data-testid={`local-ai-model-${m.id}`}
                                      className="flex items-center justify-between px-2.5 py-1.5 bg-[var(--mm-bg-elevated)]/50 border border-[var(--mm-border)]/40 mm-radius font-mono-tabular text-[11px] opacity-60 cursor-not-allowed"
                                    >
                                      <span className="truncate text-[var(--mm-fg-muted)]">
                                        {m.id}
                                      </span>
                                      <div className="flex items-center gap-1.5 shrink-0">
                                        <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                                          Text Only
                                        </span>
                                        {m.loaded && (
                                          <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]">
                                            Loaded
                                          </span>
                                        )}
                                      </div>
                                    </div>
                                  );
                                }

                                return (
                                  <button
                                    key={m.id}
                                    type="button"
                                    disabled={savingKey !== null}
                                    aria-pressed={isPinnedSelected}
                                    data-testid={`local-ai-model-${m.id}`}
                                    onClick={() =>
                                      void patchSettings(
                                        {
                                          vlm_backfill_model: m.id,
                                          vlm_backfill_policy: 'pinned',
                                        },
                                        `Pinned Local AI Vision model to ${m.id}`,
                                      )
                                    }
                                    className={`w-full text-left flex items-center justify-between px-2.5 py-1.5 border mm-radius font-mono-tabular text-[11px] transition-colors cursor-pointer ${
                                      isPinnedSelected
                                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                                        : 'border-[var(--mm-border)]/60 bg-[var(--mm-bg-elevated)] hover:border-[var(--mm-accent)]/60 hover:bg-[var(--mm-bg-elevated)]/90 text-[var(--mm-fg)]'
                                    }`}
                                  >
                                    <span className="truncate">{m.id}</span>
                                    <div className="flex items-center gap-1.5 shrink-0">
                                      {isPinnedSelected && (
                                        <span className="px-1.5 py-0.5 text-[10px] font-semibold rounded border border-[var(--mm-accent)] bg-[var(--mm-accent)]/25 text-[var(--mm-accent)]">
                                          Selected
                                        </span>
                                      )}
                                      <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                                        Vision
                                      </span>
                                      {m.loaded && (
                                        <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]">
                                          Loaded
                                        </span>
                                      )}
                                    </div>
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      )}
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="font-medium">Model Selection Mode</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Auto uses whichever Vision model is already loaded in llama-server so it
                            never interrupts anything you&apos;re using.
                          </div>
                        </div>
                        <select
                          aria-label="Model selection mode"
                          value={vlmPolicy === 'pinned_model' ? 'pinned' : vlmPolicy}
                          onChange={(e) =>
                            void patchSettings(
                              { vlm_backfill_policy: e.target.value },
                              `Model selection mode set to ${formatVlmPolicy(e.target.value)}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="prefer_loaded_vision">
                            Auto (use currently loaded model)
                          </option>
                          <option value="fast_overnight">Fast Overnight (Qwen 3.5 4B)</option>
                          <option value="pinned">Pinned Model</option>
                        </select>
                      </div>

                      <label className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60 cursor-pointer">
                        <div>
                          <div className="font-medium">Allow Automatic Model Swap</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Lets Mirrormere load or switch models in llama-server automatically when
                            needed. Turn off if you want Mirrormere to never disturb a chat model
                            you&apos;re using.
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={allowModelSwap}
                          onChange={(e) =>
                            void patchSettings(
                              { vlm_allow_model_swap: String(e.target.checked) },
                              `Automatic model swap ${e.target.checked ? 'enabled' : 'disabled'}`,
                            )
                          }
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60 flex items-center justify-between gap-3">
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="font-medium">Fast Overnight Tagging Preset</span>
                            {isOvernightPresetActive && (
                              <span
                                data-testid="overnight-preset-active-badge"
                                className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
                              >
                                Active
                              </span>
                            )}
                          </div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            One-click setup with Qwen 3.5 4B — fast photo tagging that fits
                            comfortably in 8 GB of graphics memory.
                          </div>
                        </div>
                        <button
                          type="button"
                          disabled={savingKey !== null}
                          onClick={() => void handleOvernightPreset()}
                          data-testid="overnight-preset-button"
                          className={`inline-flex items-center gap-1.5 px-3 py-1.5 border font-medium mm-radius shrink-0 transition-colors ${
                            isOvernightPresetActive
                              ? 'border-[var(--mm-success)]/60 bg-[var(--mm-success)]/15 text-[var(--mm-success)] hover:bg-[var(--mm-success)]/25'
                              : 'border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25'
                          }`}
                        >
                          {isOvernightPresetActive ? (
                            <>
                              <CheckCircle2 className="w-3.5 h-3.5" />
                              <span>Applied — Local AI tagging active</span>
                            </>
                          ) : (
                            <>
                              <Zap className="w-3.5 h-3.5" />
                              <span>Apply Overnight Preset</span>
                            </>
                          )}
                        </button>
                      </div>
                    </div>

                    <div className="pt-4 border-t border-[var(--mm-border)]">
                      <ModelsManagerPanel offlineMode={offlineMode} />
                    </div>
                  </div>
                )}

                {/* TAB 3: Cloud AI & Privacy */}
                {activeTab === 2 && (
                  <div className="space-y-4" data-testid="settings-tab-cloud">
                    <div>
                      <h3 className="text-sm font-semibold">Cloud AI &amp; Privacy Controls</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Cloud AI is completely optional and only runs when you explicitly approve
                        each request. Location and camera info are always stripped before anything
                        leaves your computer.
                      </p>
                    </div>

                    {/* Cloud AI Task Routing */}
                    <div
                      data-testid="cloud-provider-selector"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div>
                        <div className="font-medium">Cloud AI Task Routing</div>
                        <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5 leading-snug">
                          Use Google Gemini and an OpenAI-Compatible endpoint at the same time by
                          choosing which provider handles each task.
                        </p>
                      </div>

                      <div className="divide-y divide-[var(--mm-border)]/60">
                        {/* Row 1: Bulk Photo Tagging */}
                        <div className="py-2.5 first:pt-0 flex flex-wrap items-center justify-between gap-2">
                          <div className="space-y-1 min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-medium">Bulk Photo Tagging</span>
                              <span
                                data-testid="cloud-routing-tagging-model"
                                className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]"
                              >
                                {effectiveTaggingModelLabel}
                              </span>
                            </div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Accelerate AI Tagging batches across untagged photos.
                            </div>
                          </div>
                          <div
                            role="group"
                            aria-label="Bulk Photo Tagging provider"
                            className="inline-flex p-0.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius shrink-0"
                          >
                            <button
                              type="button"
                              aria-pressed={cloudProviderTagging === 'gemini'}
                              data-testid="cloud-provider-tagging-gemini"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_tagging: 'gemini' },
                                  'Bulk Photo Tagging routed to Google Gemini',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderTagging === 'gemini'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              Google Gemini
                            </button>
                            <button
                              type="button"
                              aria-pressed={cloudProviderTagging === 'anthropic'}
                              data-testid="cloud-provider-tagging-anthropic"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_tagging: 'anthropic' },
                                  'Bulk Photo Tagging routed to Anthropic Claude',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderTagging === 'anthropic'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              Claude
                            </button>
                            <button
                              type="button"
                              aria-pressed={cloudProviderTagging === 'openai_compat'}
                              data-testid="cloud-provider-tagging-openai_compat"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_tagging: 'openai_compat' },
                                  'Bulk Photo Tagging routed to OpenAI-Compatible API',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderTagging === 'openai_compat'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              OpenAI-Compatible
                            </button>
                          </div>
                        </div>

                        {/* Row 2: Photo Critique, Photo Books & Ask Mirrormere */}
                        <div className="py-2.5 flex flex-wrap items-center justify-between gap-2">
                          <div className="space-y-1 min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-medium">
                                Photo Critique, Photo Books &amp; Ask Mirrormere
                              </span>
                              <span
                                data-testid="cloud-routing-reasoning-model"
                                className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]"
                              >
                                {effectiveReasoningModelLabel}
                              </span>
                            </div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Edit suggestions, burst picks, book curation, and Ask Mirrormere.
                            </div>
                          </div>
                          <div
                            role="group"
                            aria-label="Photo Critique, Photo Books and Ask Mirrormere provider"
                            className="inline-flex p-0.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius shrink-0"
                          >
                            <button
                              type="button"
                              aria-pressed={cloudProviderReasoning === 'gemini'}
                              data-testid="cloud-provider-reasoning-gemini"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_reasoning: 'gemini' },
                                  'Critique, Photo Books & Ask Mirrormere routed to Google Gemini',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderReasoning === 'gemini'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              Google Gemini
                            </button>
                            <button
                              type="button"
                              aria-pressed={cloudProviderReasoning === 'anthropic'}
                              data-testid="cloud-provider-reasoning-anthropic"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_reasoning: 'anthropic' },
                                  'Critique, Photo Books & Ask Mirrormere routed to Anthropic Claude',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderReasoning === 'anthropic'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              Claude
                            </button>
                            <button
                              type="button"
                              aria-pressed={cloudProviderReasoning === 'openai_compat'}
                              data-testid="cloud-provider-reasoning-openai_compat"
                              disabled={savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { cloud_provider_reasoning: 'openai_compat' },
                                  'Critique, Photo Books & Ask Mirrormere routed to OpenAI-Compatible API',
                                )
                              }
                              className={`px-2.5 py-1 text-[11px] font-medium mm-radius transition-colors ${
                                cloudProviderReasoning === 'openai_compat'
                                  ? 'bg-[var(--mm-accent)] text-[#11121a]'
                                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                              }`}
                            >
                              OpenAI-Compatible
                            </button>
                          </div>
                        </div>

                        {/* Row 3: Distraction Cleanup & Best Take */}
                        <div className="pt-2.5 flex flex-wrap items-center justify-between gap-2">
                          <div className="space-y-0.5 min-w-0">
                            <div className="font-medium">Distraction Cleanup &amp; Best Take</div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Automatically uses your saved Google Gemini key for generative edits.
                            </div>
                          </div>
                          <span
                            data-testid="cloud-routing-image-badge"
                            className="inline-flex items-center px-2.5 py-1 text-[11px] font-medium rounded border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] shrink-0"
                          >
                            Google Gemini · {formatCloudModelName(imageModel)}
                          </span>
                        </div>
                      </div>
                    </div>

                    {/* Offline Mode */}
                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div className="flex items-center gap-2.5">
                        <WifiOff className="w-4 h-4 text-[var(--mm-warning)] shrink-0" />
                        <div>
                          <div className="font-medium">Offline Mode (Block All Cloud AI)</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Immediately pauses all cloud AI features and guarantees no photo data
                            leaves your computer.
                          </div>
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Offline Mode"
                        checked={offlineMode}
                        onChange={(e) =>
                          void patchSettings(
                            { offline_mode: String(e.target.checked) },
                            e.target.checked
                              ? 'Offline Mode turned on — all cloud AI blocked'
                              : 'Offline Mode turned off',
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-warning)]"
                      />
                    </label>

                    {/* Likeness References Default */}
                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">Attach Likeness References by Default</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Automatically selects sharp local face crops in the approval dialog when
                          using Nano Banana 3 so restored and cleaned faces stay authentic.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Attach Likeness References by Default"
                        checked={likenessRefsDefault}
                        onChange={(e) =>
                          void patchSettings(
                            { likeness_refs_default: String(e.target.checked) },
                            `Attach likeness references by default ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>

                    {/* Google Gemini Card */}
                    <div
                      data-testid="cloud-gemini-card"
                      className={`p-3 border bg-[var(--mm-bg)]/60 mm-radius space-y-3 ${
                        cloudProvider === 'gemini'
                          ? 'border-[var(--mm-accent)]/55'
                          : 'border-[var(--mm-border)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--mm-border)]/60">
                        <div className="flex items-center gap-2">
                          <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span className="font-semibold">Google Gemini</span>
                          {cloudProvider === 'gemini' && (
                            <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                              Active
                            </span>
                          )}
                        </div>
                        <button
                          type="button"
                          disabled={refreshingCloudModels}
                          onClick={async () => {
                            setRefreshingCloudModels(true);
                            try {
                              const res = await apiClient.refreshCloudModels({
                                provider: 'gemini',
                              });
                              const fetched = res.models ?? [];
                              setCloudModels(fetched);
                              setCachedCloudModels('gemini', fetched);
                              showNotice(
                                'ok',
                                `Loaded ${fetched.length} available Gemini models`,
                              );
                            } catch (err) {
                              showNotice('err', `Refresh models failed: ${String(err)}`);
                            } finally {
                              setRefreshingCloudModels(false);
                            }
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <RefreshCw
                            className={`w-3 h-3 ${refreshingCloudModels ? 'animate-spin' : ''}`}
                          />
                          <span>Refresh Models</span>
                        </button>
                      </div>

                      {/* Gemini API Key */}
                      <div className="space-y-2">
                        <div className="flex items-center justify-between">
                          <div className="flex items-center gap-1.5 font-medium">
                            <KeyRound className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                            <span>Gemini API Key</span>
                          </div>
                          <span
                            data-testid="gemini-key-status"
                            className={`px-2 py-0.5 text-[10px] font-mono-tabular rounded border ${
                              secretState.configured
                                ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                                : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]'
                            }`}
                          >
                            {secretState.configured
                              ? `Saved (${secretState.hint ?? '••••'})`
                              : 'Not set'}
                          </span>
                        </div>

                        <p className="text-[11px] text-[var(--mm-fg-muted)]">
                          Stored securely on this computer (never shown again after saving).
                        </p>

                        <form onSubmit={(e) => void handleSaveGeminiKey(e)} className="flex gap-2">
                          <input
                            type="password"
                            autoComplete="off"
                            value={apiKeyDraft}
                            onChange={(e) => setApiKeyDraft(e.target.value)}
                            placeholder={
                              secretState.configured
                                ? 'Enter new key to replace…'
                                : 'Paste Gemini API key…'
                            }
                            aria-label="Gemini API Key"
                            className="flex-1 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <button
                            type="submit"
                            disabled={!apiKeyDraft.trim() || savingKey === 'gemini-key'}
                            className="px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                          >
                            Save
                          </button>
                          {secretState.configured && (
                            <>
                              <button
                                type="button"
                                disabled={testingKey}
                                onClick={async () => {
                                  setTestingKey(true);
                                  try {
                                    const res = await apiClient.testGeminiApiKey();
                                    showNotice(res.valid ? 'ok' : 'err', res.message);
                                  } catch (err) {
                                    showNotice('err', `Key test failed: ${String(err)}`);
                                  } finally {
                                    setTestingKey(false);
                                  }
                                }}
                                className="px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                              >
                                {testingKey ? 'Testing…' : 'Test API Key'}
                              </button>
                              <button
                                type="button"
                                disabled={savingKey === 'gemini-key-del'}
                                onClick={() => void handleClearGeminiKey()}
                                className="px-3 py-1.5 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 mm-radius"
                              >
                                Clear
                              </button>
                            </>
                          )}
                        </form>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Photo Review &amp; Selection Model</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Used when you ask Gemini to pick the best burst shot, suggest edits, or
                            curate a photo book.
                          </div>
                        </div>
                        <select
                          aria-label="Cloud reasoning model"
                          value={
                            [
                              ...REASONING_MODEL_PRESETS,
                              ...cloudModels.filter((m) => m.supports_vision).map((m) => m.id),
                            ].includes(reasoningModel)
                              ? reasoningModel
                              : 'gemini-4-neon'
                          }
                          onChange={(e) =>
                            void patchSettings(
                              { cloud_model_reasoning: e.target.value },
                              `Photo review model set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="gemini-4-neon">Gemini 4 Neon (Default)</option>
                          <option value="gemini-4-carbon">Gemini 4 Carbon (Highest Quality)</option>
                          <option value="gemini-3.8-flash">Gemini 3.8 Flash (Fast &amp; Low-Cost)</option>
                          {cloudModels
                            .filter(
                              (m) =>
                                m.supports_vision && !REASONING_MODEL_PRESETS.includes(m.id),
                            )
                            .map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.display_name || m.id}
                              </option>
                            ))}
                        </select>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Bulk Tagging Model</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Fast, low-cost model used when you accelerate photo tagging in batches.
                          </div>
                        </div>
                        <select
                          aria-label="Cloud bulk tagging model"
                          value={
                            [
                              ...TAG_MODEL_PRESETS,
                              ...cloudModels.filter((m) => m.supports_vision).map((m) => m.id),
                            ].includes(cloudTagModel)
                              ? cloudTagModel
                              : 'gemini-3.8-flash'
                          }
                          onChange={(e) =>
                            void patchSettings(
                              { cloud_tag_model: e.target.value },
                              `Bulk tagging model set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="gemini-3.8-flash">Gemini 3.8 Flash (Default · Fastest)</option>
                          <option value="gemini-4-neon">Gemini 4 Neon</option>
                          <option value="gemini-4-carbon">Gemini 4 Carbon (Highest Quality)</option>
                          {cloudModels
                            .filter(
                              (m) => m.supports_vision && !TAG_MODEL_PRESETS.includes(m.id),
                            )
                            .map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.display_name || m.id}
                              </option>
                            ))}
                        </select>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Distraction Cleanup &amp; Best Take Model</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Removes unwanted objects or blends group shots into a separate copy —
                            your original photo is never touched.
                          </div>
                        </div>
                        <select
                          aria-label="Cloud image model"
                          value={
                            [
                              ...IMAGE_MODEL_PRESETS,
                              ...cloudModels.filter((m) => m.supports_image_gen).map((m) => m.id),
                            ].includes(imageModel)
                              ? imageModel
                              : 'gemini-nano-banana-3'
                          }
                          onChange={(e) =>
                            void patchSettings(
                              { cloud_model_image: e.target.value },
                              `Cleanup model set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="gemini-nano-banana-3">Nano Banana 3 (Default)</option>
                          <option value="gemini-3-pro-image">Gemini 3 Pro Image</option>
                          {cloudModels
                            .filter(
                              (m) =>
                                m.supports_image_gen && !IMAGE_MODEL_PRESETS.includes(m.id),
                            )
                            .map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.display_name || m.id}
                              </option>
                            ))}
                        </select>
                      </div>
                    </div>

                    {/* OpenAI-Compatible API Card */}
                    <div
                      data-testid="cloud-openai-compat-card"
                      className={`p-3 border bg-[var(--mm-bg)]/60 mm-radius space-y-3 ${
                        cloudProvider === 'openai_compat'
                          ? 'border-[var(--mm-accent)]/55'
                          : 'border-[var(--mm-border)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--mm-border)]/60">
                        <div className="flex items-center gap-2">
                          <Cloud className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span className="font-semibold">OpenAI-Compatible API</span>
                          {cloudProvider === 'openai_compat' && (
                            <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                              Active
                            </span>
                          )}
                        </div>
                        <span
                          data-testid="openai-compat-key-status"
                          className={`px-2 py-0.5 text-[10px] font-mono-tabular rounded border ${
                            openaiSecretState.configured
                              ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]'
                          }`}
                        >
                          {openaiSecretState.configured
                            ? `Saved (${openaiSecretState.hint ?? '••••'})`
                            : 'Not set'}
                        </span>
                      </div>

                      {/* Provider Presets */}
                      <div className="space-y-1.5">
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Quick Presets (or enter any custom address below)
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          {OPENAI_COMPAT_PRESETS.map((preset) => {
                            const selected =
                              openaiBaseUrlDraft.trim().replace(/\/+$/, '') ===
                              preset.baseUrl.replace(/\/+$/, '');
                            return (
                              <button
                                key={preset.id}
                                type="button"
                                data-testid={`openai-preset-${preset.id}`}
                                disabled={savingKey !== null}
                                onClick={() => {
                                  setOpenaiBaseUrlDraft(preset.baseUrl);
                                  void patchSettings(
                                    { openai_compat_base_url: preset.baseUrl },
                                    `Set OpenAI-Compatible address to ${preset.label}`,
                                  );
                                }}
                                className={`px-2.5 py-1 text-[11px] font-medium border mm-radius transition-colors ${
                                  selected
                                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                                    : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                                }`}
                              >
                                {preset.label}
                              </button>
                            );
                          })}
                        </div>
                      </div>

                      {/* Base URL */}
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">
                          Base URL
                        </span>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            aria-label="OpenAI-Compatible Base URL"
                            value={openaiBaseUrlDraft}
                            onChange={(e) => setOpenaiBaseUrlDraft(e.target.value)}
                            placeholder="https://api.openai.com/v1"
                            className="flex-1 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <button
                            type="button"
                            disabled={!openaiBaseUrlDraft.trim() || savingKey !== null}
                            onClick={() =>
                              void patchSettings(
                                { openai_compat_base_url: openaiBaseUrlDraft.trim() },
                                'Saved OpenAI-Compatible base URL',
                              )
                            }
                            className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-40 mm-radius"
                          >
                            Save URL
                          </button>
                        </div>
                      </label>

                      {/* API Key (write-only) */}
                      <div className="space-y-1.5">
                        <div className="flex items-center gap-1.5 font-medium">
                          <KeyRound className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>API Key</span>
                        </div>
                        <p className="text-[11px] text-[var(--mm-fg-muted)]">
                          Stored securely on this computer (never shown again after saving).
                        </p>
                        <form
                          onSubmit={(e) => void handleSaveOpenAiKey(e)}
                          className="flex flex-wrap gap-2"
                        >
                          <input
                            type="password"
                            autoComplete="off"
                            value={openaiApiKeyDraft}
                            onChange={(e) => setOpenaiApiKeyDraft(e.target.value)}
                            placeholder={
                              openaiSecretState.configured
                                ? 'Enter new key to replace…'
                                : 'Paste API key…'
                            }
                            aria-label="OpenAI-Compatible API Key"
                            className="flex-1 min-w-[180px] px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <button
                            type="submit"
                            data-testid="openai-compat-save-key"
                            disabled={!openaiApiKeyDraft.trim() || savingKey === 'openai-key'}
                            className="px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                          >
                            Save Key
                          </button>
                          {openaiSecretState.configured && (
                            <>
                              <button
                                type="button"
                                data-testid="openai-compat-test-key"
                                disabled={testingOpenAiKey}
                                onClick={async () => {
                                  setTestingOpenAiKey(true);
                                  try {
                                    const res = await apiClient.testOpenAiCompatApiKey(
                                      openaiBaseUrlDraft.trim() || undefined,
                                    );
                                    showNotice(res.valid ? 'ok' : 'err', res.message);
                                  } catch (err) {
                                    showNotice('err', `Connection test failed: ${String(err)}`);
                                  } finally {
                                    setTestingOpenAiKey(false);
                                  }
                                }}
                                className="px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                              >
                                {testingOpenAiKey ? 'Testing…' : 'Test Connection'}
                              </button>
                              <button
                                type="button"
                                aria-label="Clear OpenAI-Compatible API Key"
                                data-testid="openai-compat-clear-key"
                                disabled={savingKey === 'openai-key-del'}
                                onClick={() => void handleClearOpenAiKey()}
                                className="px-3 py-1.5 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/15 mm-radius"
                              >
                                Clear
                              </button>
                            </>
                          )}
                        </form>
                      </div>

                      {/* Bulk Tagging / Fast Model + Photo Review & Strong Model + Fetch Models */}
                      <div className="space-y-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div className="flex items-center justify-between gap-2">
                          <div>
                            <span className="font-medium block">Bulk Tagging / Fast Model</span>
                            <span className="text-[11px] text-[var(--mm-fg-muted)]">
                              Fast, low-cost vision model used for bulk photo tagging and as the
                              default fallback.
                            </span>
                          </div>
                          <button
                            type="button"
                            data-testid="openai-compat-fetch-models"
                            disabled={refreshingOpenAiModels}
                            onClick={async () => {
                              setRefreshingOpenAiModels(true);
                              try {
                                const res = await apiClient.refreshCloudModels({
                                  provider: 'openai_compat',
                                  base_url: openaiBaseUrlDraft.trim() || undefined,
                                });
                                const fetched = res.models ?? [];
                                setOpenaiModels(fetched);
                                setCachedCloudModels('openai_compat', fetched);
                                showNotice(
                                  'ok',
                                  `Fetched ${fetched.length} models from endpoint`,
                                );
                              } catch (err) {
                                showNotice('err', `Fetch models failed: ${String(err)}`);
                              } finally {
                                setRefreshingOpenAiModels(false);
                              }
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius shrink-0"
                          >
                            <RefreshCw
                              className={`w-3 h-3 ${refreshingOpenAiModels ? 'animate-spin' : ''}`}
                            />
                            <span>Fetch Models</span>
                          </button>
                        </div>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            spellCheck={false}
                            autoComplete="off"
                            autoCorrect="off"
                            autoCapitalize="off"
                            aria-label="OpenAI-Compatible Vision Model"
                            value={openaiModelDraft}
                            onChange={(e) => setOpenaiModelDraft(e.target.value)}
                            placeholder="e.g. gpt-4.1-mini"
                            className="flex-1 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                          <button
                            type="button"
                            disabled={!openaiModelDraft.trim() || savingKey !== null}
                            onClick={() =>
                              void patchSettings(
                                { openai_compat_model: openaiModelDraft.trim() },
                                `Bulk tagging / fast model set to ${openaiModelDraft.trim()}`,
                              )
                            }
                            className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-40 mm-radius"
                          >
                            Save Model
                          </button>
                        </div>

                        {/* Photo Review & Strong Model */}
                        <div className="space-y-1.5 pt-2 border-t border-[var(--mm-border)]/40">
                          <div>
                            <div className="font-medium">Photo Review &amp; Strong Model</div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Stronger vision model used for edit suggestions, burst picks, photo
                              books, and Ask Mirrormere.
                            </div>
                          </div>
                          <select
                            aria-label="OpenAI-Compatible Strong Model"
                            data-testid="openai-compat-reasoning-model-select"
                            value={openaiReasoningModelDraft.trim()}
                            disabled={savingKey !== null}
                            onChange={(e) => {
                              const nextVal = e.target.value;
                              setOpenaiReasoningModelDraft(nextVal);
                              void patchSettings(
                                { openai_compat_reasoning_model: nextVal },
                                nextVal
                                  ? `Photo review & strong model set to ${nextVal}`
                                  : 'Photo review & strong model set to match Bulk Tagging Model',
                              );
                            }}
                            className="w-full px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          >
                            <option value="">
                              Same as Bulk Tagging Model ({effectiveOpenAiModel})
                            </option>
                            {openaiVisionModels.map((m) => (
                              <option key={m.id} value={m.id}>
                                {formatCloudModelOptionLabel('openai_compat', m)}
                              </option>
                            ))}
                            {openaiReasoningModelDraft.trim() &&
                              !openaiVisionModels.some(
                                (m) => m.id === openaiReasoningModelDraft.trim(),
                              ) && (
                                <option value={openaiReasoningModelDraft.trim()}>
                                  {openaiReasoningModelDraft.trim()}
                                </option>
                              )}
                          </select>
                          <div className="flex gap-2">
                            <input
                              type="text"
                              spellCheck={false}
                              autoComplete="off"
                              autoCorrect="off"
                              autoCapitalize="off"
                              aria-label="OpenAI-Compatible Strong Model ID"
                              data-testid="openai-compat-reasoning-model-input"
                              value={openaiReasoningModelDraft}
                              onChange={(e) => setOpenaiReasoningModelDraft(e.target.value)}
                              placeholder={`Optional custom strong model (blank = ${effectiveOpenAiModel})`}
                              className="flex-1 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                            />
                            <button
                              type="button"
                              data-testid="openai-compat-save-reasoning-model"
                              disabled={savingKey !== null}
                              onClick={() => {
                                const trimmed = openaiReasoningModelDraft.trim();
                                setOpenaiReasoningModelDraft(trimmed);
                                void patchSettings(
                                  { openai_compat_reasoning_model: trimmed },
                                  trimmed
                                    ? `Photo review & strong model set to ${trimmed}`
                                    : 'Photo review & strong model set to match Bulk Tagging Model',
                                );
                              }}
                              className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] disabled:opacity-40 mm-radius"
                            >
                              Save Strong
                            </button>
                          </div>
                        </div>

                        {openaiModels.length > 0 && (
                          <div className="space-y-1 pt-1">
                            <span className="text-[10px] text-[var(--mm-fg-muted)] block">
                              Fetched Models (click to set Bulk Tagging / Fast Model)
                            </span>
                            <div className="max-h-32 overflow-y-auto space-y-1 pr-1">
                              {openaiModels.map((m) => {
                                const selected = openaiModelDraft.trim() === m.id;
                                return (
                                  <button
                                    key={m.id}
                                    type="button"
                                    onClick={() => {
                                      setOpenaiModelDraft(m.id);
                                      void patchSettings(
                                        { openai_compat_model: m.id },
                                        `Bulk tagging / fast model set to ${m.id}`,
                                      );
                                    }}
                                    className={`w-full text-left flex items-center justify-between px-2 py-1 text-[11px] font-mono-tabular border mm-radius ${
                                      selected
                                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-fg)]'
                                        : 'border-[var(--mm-border)]/60 bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/60'
                                    }`}
                                  >
                                    <span className="truncate">{m.display_name || m.id}</span>
                                    {m.supports_vision && (
                                      <span className="px-1.5 py-0.5 text-[9px] rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] shrink-0">
                                        Vision
                                      </span>
                                    )}
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        )}
                      </div>

                      {/* Optional Cost Estimate Rates */}
                      <div className="space-y-1.5 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">
                            Cost Estimate Rates (Optional · USD per 1M tokens)
                          </div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Helps keep cost estimates and your monthly spend cap accurate for any
                            endpoint.
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <label className="inline-flex items-center gap-1.5">
                            <span className="text-[11px] text-[var(--mm-fg-muted)]">Input $</span>
                            <input
                              type="number"
                              min={0}
                              step={0.01}
                              value={openaiInputPriceDraft}
                              onChange={(e) => setOpenaiInputPriceDraft(e.target.value)}
                              placeholder="0.40"
                              aria-label="OpenAI-Compatible input cost per 1M tokens"
                              className="w-20 px-2 py-1 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="inline-flex items-center gap-1.5">
                            <span className="text-[11px] text-[var(--mm-fg-muted)]">Output $</span>
                            <input
                              type="number"
                              min={0}
                              step={0.01}
                              value={openaiOutputPriceDraft}
                              onChange={(e) => setOpenaiOutputPriceDraft(e.target.value)}
                              placeholder="1.60"
                              aria-label="OpenAI-Compatible output cost per 1M tokens"
                              className="w-20 px-2 py-1 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <button
                            type="button"
                            disabled={savingKey !== null}
                            onClick={() =>
                              void patchSettings(
                                {
                                  openai_compat_input_price_per_m: openaiInputPriceDraft.trim(),
                                  openai_compat_output_price_per_m: openaiOutputPriceDraft.trim(),
                                },
                                'Saved cost estimate rates',
                              )
                            }
                            className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                          >
                            Save Rates
                          </button>
                        </div>
                      </div>
                    </div>

                    {/* Anthropic Claude Card */}
                    <div
                      data-testid="cloud-anthropic-card"
                      className={`p-3 border bg-[var(--mm-bg)]/60 mm-radius space-y-3 ${
                        cloudProvider === 'anthropic'
                          ? 'border-[var(--mm-accent)]/55'
                          : 'border-[var(--mm-border)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--mm-border)]/60">
                        <div className="flex items-center gap-2">
                          <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span className="font-semibold">Anthropic Claude</span>
                          {cloudProvider === 'anthropic' && (
                            <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                              Active
                            </span>
                          )}
                        </div>
                        <button
                          type="button"
                          disabled={refreshingAnthropicModels || !anthropicSecretState.configured}
                          onClick={async () => {
                            setRefreshingAnthropicModels(true);
                            try {
                              const res = await apiClient.refreshCloudModels({
                                provider: 'anthropic',
                              });
                              const fetched = res.models ?? [];
                              setAnthropicModels(fetched);
                              setCachedCloudModels('anthropic', fetched);
                              showNotice(
                                'ok',
                                `Loaded ${fetched.length} available Anthropic Claude models`,
                              );
                            } catch (err) {
                              showNotice('err', `Refresh Claude models failed: ${String(err)}`);
                            } finally {
                              setRefreshingAnthropicModels(false);
                            }
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius disabled:opacity-50"
                        >
                          <RefreshCw
                            className={`w-3 h-3 ${refreshingAnthropicModels ? 'animate-spin' : ''}`}
                          />
                          Refresh Models
                        </button>
                      </div>

                      {/* Anthropic API Key */}
                      <form onSubmit={handleSaveAnthropicKey} className="space-y-2">
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <KeyRound className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                            <span className="font-medium">Anthropic API Key</span>
                          </div>
                          <span
                            data-testid="anthropic-key-status"
                            className={`text-[11px] ${
                              anthropicSecretState.configured
                                ? 'text-[var(--mm-success)]'
                                : 'text-[var(--mm-fg-muted)]'
                            }`}
                          >
                            {anthropicSecretState.configured
                              ? `Saved (${anthropicSecretState.hint ?? 'hidden'})`
                              : 'Not saved'}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="password"
                            autoComplete="off"
                            value={anthropicApiKeyDraft}
                            onChange={(e) => setAnthropicApiKeyDraft(e.target.value)}
                            placeholder="Paste sk-ant-... API key"
                            aria-label="Anthropic API Key"
                            className="flex-1 min-w-[200px] px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius focus:outline-none focus:border-[var(--mm-accent)]"
                          />
                          <button
                            type="submit"
                            disabled={!anthropicApiKeyDraft.trim() || savingKey !== null}
                            className="px-3 py-1.5 bg-[var(--mm-accent)] text-[#11121a] font-medium mm-radius disabled:opacity-50"
                          >
                            Save Key
                          </button>
                          {anthropicSecretState.configured && (
                            <>
                              <button
                                type="button"
                                disabled={testingAnthropicKey}
                                onClick={async () => {
                                  setTestingAnthropicKey(true);
                                  try {
                                    const res = await apiClient.testAnthropicApiKey();
                                    showNotice(res.valid ? 'ok' : 'err', res.message);
                                  } catch (err) {
                                    showNotice('err', `Key test failed: ${String(err)}`);
                                  } finally {
                                    setTestingAnthropicKey(false);
                                  }
                                }}
                                className="px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius disabled:opacity-50"
                              >
                                {testingAnthropicKey ? 'Testing...' : 'Test Key'}
                              </button>
                              <button
                                type="button"
                                disabled={savingKey !== null}
                                onClick={handleClearAnthropicKey}
                                className="px-2.5 py-1.5 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] bg-[var(--mm-danger)]/10 mm-radius disabled:opacity-50"
                              >
                                Clear
                              </button>
                            </>
                          )}
                        </div>
                      </form>

                      {/* Claude Tagging & Reasoning Models */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-2 border-t border-[var(--mm-border)]/60">
                        <label className="space-y-1">
                          <span className="text-[11px] font-medium text-[var(--mm-fg-muted)] block">
                            Fast Tagging Model
                          </span>
                          <div className="flex items-center gap-1.5">
                            <input
                              type="text"
                              value={anthropicModelDraft}
                              onChange={(e) => setAnthropicModelDraft(e.target.value)}
                              placeholder="claude-haiku-4-5"
                              aria-label="Anthropic fast tagging model"
                              className="flex-1 min-w-0 px-2 py-1 font-mono-tabular text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                            <button
                              type="button"
                              disabled={!anthropicModelDraft.trim() || savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  { anthropic_model: anthropicModelDraft.trim() },
                                  'Saved Anthropic tagging model',
                                )
                              }
                              className="px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                            >
                              Save
                            </button>
                          </div>
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-medium text-[var(--mm-fg-muted)] block">
                            Reasoning &amp; Critique Model
                          </span>
                          <div className="flex items-center gap-1.5">
                            <input
                              type="text"
                              value={anthropicReasoningModelDraft}
                              onChange={(e) => setAnthropicReasoningModelDraft(e.target.value)}
                              placeholder="claude-sonnet-4-6"
                              aria-label="Anthropic reasoning model"
                              className="flex-1 min-w-0 px-2 py-1 font-mono-tabular text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                            <button
                              type="button"
                              disabled={!anthropicReasoningModelDraft.trim() || savingKey !== null}
                              onClick={() =>
                                void patchSettings(
                                  {
                                    anthropic_reasoning_model:
                                      anthropicReasoningModelDraft.trim(),
                                  },
                                  'Saved Anthropic reasoning model',
                                )
                              }
                              className="px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                            >
                              Save
                            </button>
                          </div>
                        </label>
                      </div>

                      {anthropicVisionModels.length > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {anthropicVisionModels.slice(0, 8).map((m) => (
                            <button
                              key={m.id}
                              type="button"
                              onClick={() => {
                                setAnthropicReasoningModelDraft(m.id);
                                void patchSettings(
                                  { anthropic_reasoning_model: m.id },
                                  `Selected ${m.id} for Claude reasoning`,
                                );
                              }}
                              className="px-2 py-1 text-[10px] font-mono-tabular border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                            >
                              {formatCloudModelOptionLabel('anthropic', m)}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Cloud Parallel Speed & Monthly Spend Cap */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-4">
                        <div>
                          <div className="font-medium">Parallel Cloud Tasks</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Runs up to {cloudConcurrency} cloud tagging requests at once for faster
                            batch tagging.
                          </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <input
                            type="range"
                            min={1}
                            max={16}
                            step={1}
                            value={cloudConcurrency}
                            aria-label="Parallel cloud tasks"
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'cloud_concurrency',
                                e.target.value,
                                `Parallel cloud tasks set to ${e.target.value}`,
                              )
                            }
                            className="w-28 accent-[var(--mm-accent)]"
                          />
                          <span className="font-mono-tabular w-6 text-right">
                            {cloudConcurrency}
                          </span>
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Monthly Spend Cap (USD)</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Maximum you can spend on cloud AI each month. Requests that would go
                            over this limit are blocked automatically.
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono-tabular text-[var(--mm-fg-muted)]">$</span>
                          <input
                            type="number"
                            min={0}
                            step={1}
                            value={budgetDraft}
                            onChange={(e) => setBudgetDraft(e.target.value)}
                            aria-label="Monthly spend cap USD"
                            className="w-20 px-2 py-1 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          />
                          <button
                            type="button"
                            onClick={() =>
                              void patchSettings(
                                { cloud_monthly_budget_usd: budgetDraft },
                                `Monthly spend cap set to $${budgetDraft}`,
                              )
                            }
                            className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                          >
                            Save
                          </button>
                        </div>
                      </div>
                    </div>

                    {/* Monthly Spend & Activity Log */}
                    <div
                      data-testid="cloud-spend-ledger"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div className="flex items-center justify-between">
                        <div className="font-medium">
                          Monthly Spend &amp; Activity Log
                          {cloudLedger?.month_utc ? ` (${cloudLedger.month_utc})` : ''}
                        </div>
                        {cloudLedger && (
                          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                            ${cloudLedger.monthly_spent_usd.toFixed(4)} / $
                            {cloudLedger.monthly_budget_usd.toFixed(2)} · {cloudLedger.total_calls}{' '}
                            requests ({cloudLedger.blocked_calls} blocked)
                          </span>
                        )}
                      </div>

                      {cloudLedger && (
                        <>
                          <div className="h-1.5 w-full rounded-full bg-[var(--mm-bg-elevated)] overflow-hidden">
                            <div
                              className="h-full bg-[var(--mm-accent)]"
                              style={{
                                width: `${
                                  cloudLedger.monthly_budget_usd > 0
                                    ? Math.min(
                                        100,
                                        (cloudLedger.monthly_spent_usd /
                                          cloudLedger.monthly_budget_usd) *
                                          100,
                                      )
                                    : 0
                                }%`,
                              }}
                            />
                          </div>

                          {cloudLedger.entries.length === 0 ? (
                            <p className="text-[11px] text-[var(--mm-fg-muted)]">
                              No cloud AI requests recorded this month.
                            </p>
                          ) : (
                            <div className="overflow-x-auto">
                              <table className="w-full text-left text-[11px] border-collapse">
                                <thead>
                                  <tr className="border-b border-[var(--mm-border)] text-[10px] text-[var(--mm-fg-muted)]">
                                    <th className="py-1 pr-2">Time</th>
                                    <th className="py-1 pr-2">Task</th>
                                    <th className="py-1 pr-2">Model</th>
                                    <th className="py-1 pr-2">Tokens</th>
                                    <th
                                      className="py-1 pr-2"
                                      title="Resized preview (location & camera info stripped)"
                                    >
                                      Resized Preview
                                    </th>
                                    <th className="py-1 pr-2">Cost</th>
                                    <th className="py-1">Status</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {cloudLedger.entries.map((entry) => (
                                    <tr
                                      key={entry.id}
                                      className="border-b border-[var(--mm-border)]/40 last:border-0"
                                    >
                                      <td className="py-1 pr-2 font-mono-tabular text-[var(--mm-fg-muted)]">
                                        {entry.created_at.replace('T', ' ').slice(0, 16)}
                                      </td>
                                      <td className="py-1 pr-2">
                                        {formatCloudOperation(entry.operation_type)}
                                      </td>
                                      <td className="py-1 pr-2 font-mono-tabular">
                                        {entry.model_id}
                                      </td>
                                      <td className="py-1 pr-2 font-mono-tabular text-[var(--mm-fg-muted)]">
                                        {entry.input_tokens ?? 0}/{entry.output_tokens ?? 0}
                                      </td>
                                      <td
                                        className="py-1 pr-2 font-mono-tabular text-[var(--mm-fg-muted)]"
                                        title="Resized preview (location & camera info stripped)"
                                      >
                                        {entry.proxy_width && entry.proxy_height
                                          ? `${entry.proxy_width}×${entry.proxy_height}`
                                          : '—'}
                                      </td>
                                      <td className="py-1 pr-2 font-mono-tabular">
                                        ${(entry.estimated_cost_usd ?? 0).toFixed(4)}
                                      </td>
                                      <td className="py-1" title={entry.error_message ?? undefined}>
                                        <span
                                          className={
                                            entry.status === 'succeeded'
                                              ? 'text-[var(--mm-success)]'
                                              : entry.status.startsWith('blocked')
                                                ? 'text-[var(--mm-warning)]'
                                                : 'text-[var(--mm-danger)]'
                                          }
                                        >
                                          {formatCloudStatus(entry.status)}
                                        </span>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                )}

                {/* TAB 4: Faces & Location */}
                {activeTab === 3 && (
                  <div className="space-y-4" data-testid="settings-tab-faces-location">
                    <div>
                      <h3 className="text-sm font-semibold">Faces &amp; Places (100% Offline)</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Face grouping and city/landmark lookups run completely offline on your
                        computer without using graphics memory or sending photos anywhere.
                      </p>
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-4">
                        <div>
                          <div className="font-medium">Face Detection Speed</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            How many processor threads Mirrormere uses to find faces in the
                            background (uses zero graphics memory).
                          </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <input
                            type="range"
                            min={1}
                            max={Math.max(4, hw?.cpu_cores ?? 16)}
                            value={faceThreads}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'face_cpu_threads',
                                e.target.value,
                                `Face detection speed set to ${e.target.value} threads`,
                              )
                            }
                            aria-label="Face detection speed threads"
                            className="w-28 accent-[var(--mm-accent)]"
                          />
                          <span className="font-mono-tabular w-16 text-right">
                            {faceThreads} threads
                          </span>
                        </div>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Auto-Match Confidence
                            </span>
                            <span className="font-mono-tabular">
                              {Math.round(faceAutoAssign * 100)}%
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Higher = fewer mistakes when automatically labeling a face as someone
                            you&apos;ve named.
                          </p>
                          <input
                            type="range"
                            min={0.45}
                            max={0.85}
                            step={0.01}
                            value={faceAutoAssign}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'face_auto_assign_threshold',
                                e.target.value,
                                `Auto-match confidence set to ${Math.round(Number(e.target.value) * 100)}%`,
                              )
                            }
                            aria-label="Auto-Match Confidence"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Suggestion Confidence
                            </span>
                            <span className="font-mono-tabular">
                              {Math.round(faceSuggest * 100)}%
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Controls when Mirrormere asks &ldquo;Is this the same person?&rdquo;
                            for you to confirm.
                          </p>
                          <input
                            type="range"
                            min={0.35}
                            max={0.75}
                            step={0.01}
                            value={faceSuggest}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'face_suggest_threshold',
                                e.target.value,
                                `Suggestion confidence set to ${Math.round(Number(e.target.value) * 100)}%`,
                              )
                            }
                            aria-label="Suggestion Confidence"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Lookalike Safety Margin
                            </span>
                            <span className="font-mono-tabular">
                              {Math.round(faceMinMargin * 100)}%
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Avoids mixing up siblings or lookalikes by requiring a clear lead over
                            the next closest person.
                          </p>
                          <input
                            type="range"
                            min={0.01}
                            max={0.2}
                            step={0.01}
                            value={faceMinMargin}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'face_min_margin',
                                e.target.value,
                                `Lookalike safety margin set to ${Math.round(Number(e.target.value) * 100)}%`,
                              )
                            }
                            aria-label="Lookalike Safety Margin"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Minimum Face Clarity
                            </span>
                            <span className="font-mono-tabular">
                              {Math.round(faceDetMinScore * 100)}%
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Higher = skips tiny, blurry background faces and false detections.
                          </p>
                          <input
                            type="range"
                            min={0.3}
                            max={0.9}
                            step={0.02}
                            value={faceDetMinScore}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'face_det_min_score',
                                e.target.value,
                                `Minimum face clarity set to ${Math.round(Number(e.target.value) * 100)}%`,
                              )
                            }
                            aria-label="Minimum Face Clarity"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                      </div>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60 flex items-center justify-between gap-3">
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Group unnamed faces that look like the same person so you can name them
                          together.
                        </div>
                        <button
                          type="button"
                          disabled={savingKey === 'recluster'}
                          onClick={async () => {
                            setSavingKey('recluster');
                            try {
                              await apiClient.reclusterFaces();
                              showNotice('ok', 'Started grouping unnamed faces');
                            } catch (err) {
                              showNotice('err', `Could not group faces: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 font-medium mm-radius shrink-0"
                        >
                          <RefreshCw className={`w-3.5 h-3.5 ${savingKey === 'recluster' ? 'animate-spin' : ''}`} />
                          <span>Group Unnamed Faces Now</span>
                        </button>
                      </div>
                    </div>

                    {/* Offline Places & Landmarks Database Card */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-1.5 font-medium">
                          <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Offline Places &amp; Landmarks Database</span>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border ${
                              geoStatus?.installed
                                ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                                : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                            }`}
                          >
                            {geoStatus?.installed ? (
                              <CheckCircle2 className="w-3 h-3" />
                            ) : (
                              <ShieldAlert className="w-3 h-3" />
                            )}
                            {geoStatus?.installed ? 'Installed' : 'Not Installed'}
                          </span>
                          <span
                            data-testid="geonames-landmarks-badge"
                            className={`px-1.5 py-0.5 text-[10px] font-medium rounded border ${
                              geoStatus?.has_landmarks
                                ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)]'
                            }`}
                          >
                            Landmarks: {geoStatus?.has_landmarks ? 'Included' : 'Not Installed'}
                          </span>
                        </div>
                      </div>

                      <div className="text-[11px] text-[var(--mm-fg-muted)] space-y-0.5">
                        <div>
                          Places indexed:{' '}
                          <span className="font-mono-tabular text-[var(--mm-fg)]">
                            {(geoStatus?.place_count ?? 0).toLocaleString()}
                          </span>
                        </div>
                        {geoStatus?.path && (
                          <div className="font-mono-tabular text-[10px] truncate">
                            Database file: {geoStatus.path}
                          </div>
                        )}
                      </div>
                    </div>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">Pet Recognition (Local)</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Finds and groups dogs, cats, and other pets privately on your computer so
                          you can browse them under People &amp; Pets.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Pet Recognition (Local)"
                        checked={petReidEnabled}
                        onChange={(e) =>
                          void patchSettings(
                            { pet_reid_enabled: String(e.target.checked) },
                            `Pet recognition ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">
                          Estimate Missing Locations with Local AI
                        </div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          When a photo has no GPS coordinates, lets local AI estimate the city or
                          landmark from the image. Never overwrites real GPS data or your manual
                          edits.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        checked={vlmMissingGps}
                        onChange={(e) =>
                          void patchSettings(
                            { vlm_infer_missing_gps: String(e.target.checked) },
                            `AI location estimates ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">Automatic Text Recognition (OCR)</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Automatically reads text inside signs, menus, receipts, and screenshots
                          privately on your processor so you can search and copy it.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Automatic Text Recognition (OCR)"
                        checked={ocrEnabled}
                        onChange={(e) =>
                          void patchSettings(
                            { ocr_enabled: String(e.target.checked) },
                            `Automatic text recognition ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">Automatic Video Speech Transcription</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Opt-in. Transcribes spoken audio in videos privately on your processor so
                          you can search quotes and jump to exact timestamps. You can also
                          transcribe any video on demand from the Inspector.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Automatic Video Speech Transcription"
                        checked={audioTranscriptionEnabled}
                        onChange={(e) =>
                          void patchSettings(
                            { audio_transcription_enabled: String(e.target.checked) },
                            `Automatic video speech transcription ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">Online Map Background Tiles</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Off by default for 100% offline privacy. Enable to load street-level map
                          background tiles from OpenStreetMap when Offline Mode is off.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Online Map Background Tiles"
                        checked={mapOnlineTiles}
                        disabled={offlineMode}
                        onChange={(e) =>
                          void patchSettings(
                            { map_online_tiles: String(e.target.checked) },
                            `Online map background tiles ${e.target.checked ? 'enabled' : 'disabled'}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)] disabled:opacity-50"
                      />
                    </label>
                  </div>
                )}

                {/* TAB 5: Performance & Hardware */}
                {activeTab === 4 && (
                  <div className="space-y-4" data-testid="settings-tab-performance">
                    <div>
                      <h3 className="text-sm font-semibold">Performance &amp; Hardware</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Your computer&apos;s detected hardware and controls for how gently
                        Mirrormere runs background tasks.
                      </p>
                    </div>

                    {hw && (
                      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 font-mono-tabular">
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">PROCESSOR</div>
                          <div className="text-sm font-semibold mt-0.5">{hw.cpu_cores} cores</div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">MEMORY</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.ram_gib.toFixed(1)} GiB
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius col-span-2 sm:col-span-1">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">GRAPHICS</div>
                          <div className="text-xs font-semibold mt-1 truncate" title={hw.gpu_name ?? 'None'}>
                            {hw.gpu_name ?? 'CPU Only'}
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">GPU MEMORY</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.vram_mib ? `${hw.vram_mib} MiB` : '—'}
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">FREE SPACE</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.disk_free_gib.toFixed(0)} GiB
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="font-medium">Background Speed Profile</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Automatically balances import, thumbnail, and AI speed so your computer
                            stays responsive while you work.
                          </div>
                        </div>
                        <select
                          aria-label="Background speed profile"
                          value={perfProfile}
                          onChange={(e) =>
                            void patchSettings(
                              { performance_profile: e.target.value },
                              `Background speed set to ${formatPerfProfile(e.target.value)}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="auto">Automatic (Recommended)</option>
                          <option value="balanced">Balanced</option>
                          <option value="quiet">Quiet (Low Fan / Heat)</option>
                          <option value="overnight">Overnight Max Speed</option>
                          <option value="custom">Custom</option>
                        </select>
                      </div>

                      <label className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60 cursor-pointer">
                        <div>
                          <div className="font-medium">Pause Heavy Tasks on Battery</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Automatically pauses AI photo tagging and face detection when unplugged
                            to save laptop battery.
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={pauseOnBattery}
                          onChange={(e) =>
                            void patchSettings(
                              { pause_on_battery: String(e.target.checked) },
                              `Battery auto-pause ${e.target.checked ? 'enabled' : 'disabled'}`,
                            )
                          }
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>
                    </div>

                    {/* Thermal Protection & SSD Safety */}
                    <div
                      data-testid="settings-thermal-section"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                        <Thermometer className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Thermal Protection &amp; SSD Safety</span>
                      </div>

                      <label className="flex items-center justify-between gap-3 cursor-pointer">
                        <div>
                          <div className="font-medium">Automatic Thermal Guard</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Protects your laptop and NVMe SSD during long indexing runs by pacing
                            Local AI when warm and pausing heavy queues until cooled.
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          aria-label="Automatic Thermal Guard"
                          data-testid="thermal-guard-toggle"
                          checked={thermalGuardEnabled}
                          onChange={(e) =>
                            void patchSettings(
                              { thermal_guard_enabled: String(e.target.checked) },
                              `Automatic Thermal Guard ${e.target.checked ? 'enabled' : 'disabled'}`,
                            )
                          }
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>

                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              CPU / GPU Pause Temperature
                            </span>
                            <span
                              data-testid="thermal-max-cpu-gpu-value"
                              className="font-mono-tabular"
                            >
                              {thermalMaxCpuGpu}°C
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Pauses heavy queues at {thermalMaxCpuGpu}°C and auto-resumes once
                            cooled to {thermalMaxCpuGpu - 8}°C.
                          </p>
                          <input
                            type="range"
                            min={60}
                            max={95}
                            step={1}
                            value={thermalMaxCpuGpu}
                            disabled={!thermalGuardEnabled}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'thermal_max_cpu_gpu_c',
                                e.target.value,
                                `CPU / GPU pause temperature set to ${e.target.value}°C`,
                              )
                            }
                            aria-label="CPU / GPU Pause Temperature"
                            data-testid="thermal-max-cpu-gpu-input"
                            className="w-full accent-[var(--mm-accent)] disabled:opacity-45"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              NVMe SSD Pause Temperature
                            </span>
                            <span
                              data-testid="thermal-max-nvme-value"
                              className="font-mono-tabular"
                            >
                              {thermalMaxNvme}°C
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Protects your NVMe drive by pausing at {thermalMaxNvme}°C and
                            auto-resuming at {thermalMaxNvme - 6}°C.
                          </p>
                          <input
                            type="range"
                            min={45}
                            max={70}
                            step={1}
                            value={thermalMaxNvme}
                            disabled={!thermalGuardEnabled}
                            onChange={(e) =>
                              scheduleSliderPatch(
                                'thermal_max_nvme_c',
                                e.target.value,
                                `NVMe SSD pause temperature set to ${e.target.value}°C`,
                              )
                            }
                            aria-label="NVMe SSD Pause Temperature"
                            data-testid="thermal-max-nvme-input"
                            className="w-full accent-[var(--mm-accent)] disabled:opacity-45"
                          />
                        </label>
                      </div>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60">
                        <label className="block space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Local AI Cool-Down Pause Between Photos
                            </span>
                            <span
                              data-testid="vlm-cooldown-seconds-value"
                              className="font-mono-tabular"
                            >
                              {vlmCooldownSeconds.toFixed(1)}s
                            </span>
                          </div>
                          <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                            Short cool-down gap between GPU tagging jobs so your laptop runs in
                            cool bursts instead of heat-soaking (automatically doubled when warm).
                          </p>
                          <input
                            type="range"
                            min={0}
                            max={30}
                            step={0.5}
                            value={vlmCooldownSeconds}
                            onChange={(e) => {
                              const formatted = Number(e.target.value).toFixed(1);
                              scheduleSliderPatch(
                                'vlm_cooldown_seconds',
                                formatted,
                                `Local AI cool-down pause set to ${formatted}s`,
                              );
                            }}
                            aria-label="Local AI Cool-Down Pause Between Photos"
                            data-testid="vlm-cooldown-seconds-input"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                      </div>
                    </div>
                  </div>
                )}

                {/* TAB 6: Privacy & Ops (Appearance & Data) */}
                {activeTab === 5 && (
                  <div className="space-y-4" data-testid="settings-tab-appearance">
                    <div>
                      <h3 className="text-sm font-semibold">Privacy, Ops &amp; Appearance</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Control Global Offline Mode, customize colors, back up your catalog
                        database, or transfer settings to another computer.
                      </p>
                    </div>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div className="flex items-center gap-2.5">
                        <WifiOff className="w-4 h-4 text-[var(--mm-warning)] shrink-0" />
                        <div>
                          <div className="font-medium">Global Offline Mode</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Blocks all Cloud AI requests, online map tiles, and local AI model
                            downloads so zero network traffic leaves your machine.
                          </div>
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Global Offline Mode"
                        data-testid="privacy-offline-mode-toggle"
                        checked={offlineMode}
                        onChange={(e) =>
                          void patchSettings(
                            { offline_mode: String(e.target.checked) },
                            e.target.checked
                              ? 'Global Offline Mode enabled — all external traffic blocked'
                              : 'Global Offline Mode disabled',
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-warning)]"
                      />
                    </label>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <label className="flex items-center justify-between gap-3 cursor-pointer">
                        <div>
                          <div className="font-medium">Sync with Omarchy Desktop Theme</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Active theme: {formatThemeSource(theme.source)}
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={omarchySync}
                          onChange={(e) => {
                            const nextSync = e.target.checked;
                            setThemeMode(nextSync ? 'omarchy' : 'dark');
                            void patchSettings(
                              { omarchy_theme_sync: String(nextSync) },
                              nextSync
                                ? 'Live Omarchy theme sync enabled'
                                : 'Switched to built-in dark theme',
                            );
                          }}
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div className="font-medium">Theme Mode</div>
                        <div className="flex items-center gap-1">
                          {(['omarchy', 'dark', 'light', 'system'] as ThemeMode[]).map((m) => (
                            <button
                              key={m}
                              type="button"
                              onClick={() => {
                                setThemeMode(m);
                                void patchSettings({ theme_mode: m });
                              }}
                              className={`px-2.5 py-1 text-[11px] capitalize border mm-radius ${
                                mode === m
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]'
                              }`}
                            >
                              {m}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>

                    {/* Theme Colors Preview */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2.5">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-1.5 font-medium">
                          <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Theme Colors</span>
                        </div>
                        <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          Corner roundness: {activeTokens.radius_px}px
                        </span>
                      </div>

                      <div className="grid grid-cols-3 sm:grid-cols-5 gap-2">
                        {(
                          [
                            ['Background', activeTokens.bg],
                            ['Surface', activeTokens.bg_elevated],
                            ['Text', activeTokens.fg],
                            ['Muted Text', activeTokens.fg_muted],
                            ['Accent', activeTokens.accent],
                            ['Border', activeTokens.border],
                            ['Success', activeTokens.success],
                            ['Warning', activeTokens.warning],
                            ['Danger', activeTokens.danger],
                          ] as Array<[string, string]>
                        ).map(([name, hex]) => (
                          <div
                            key={name}
                            className="p-2 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] mm-radius space-y-1.5"
                          >
                            <div
                              className="h-5 w-full rounded border border-white/10"
                              style={{ backgroundColor: hex }}
                            />
                            <div className="text-[10px] font-medium truncate">{name}</div>
                            <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                              {hex}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Catalog Backup, Health & Settings Transfer */}
                    <div
                      data-testid="settings-ops-backup-card"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div>
                        <div className="flex items-center gap-1.5 font-medium">
                          <DatabaseBackup className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Catalog Backup, Health &amp; Settings</span>
                        </div>
                        <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                          Safely back up your ratings, albums, faces, and tags (compressed snapshot
                          — your original photo files are not duplicated).
                        </p>
                      </div>

                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          disabled={savingKey !== null}
                          onClick={async () => {
                            setSavingKey('ops-backup');
                            try {
                              const res = await apiClient.createOnlineBackup();
                              setBackupResult(res);
                              showNotice('ok', `Catalog backup saved: ${res.filename}`);
                            } catch (err) {
                              showNotice('err', `Backup failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          title="Creates a safe compressed SQLite snapshot (zstd) while Mirrormere is running"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                        >
                          <DatabaseBackup className="w-3.5 h-3.5" />
                          <span>Create Compressed Catalog Backup</span>
                        </button>

                        <button
                          type="button"
                          disabled={savingKey !== null}
                          onClick={async () => {
                            setSavingKey('ops-verify');
                            try {
                              const res = await apiClient.verifyCatalogHealth();
                              setVerifyResult(res);
                              showNotice(
                                res.ok ? 'ok' : 'err',
                                res.ok
                                  ? 'Catalog health check passed'
                                  : `Catalog health check found issues (${res.integrity_status})`,
                              );
                            } catch (err) {
                              showNotice('err', `Health check failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          title="Runs SQLite integrity check and checks for unused previews or failed tasks"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <ShieldCheck className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                          <span>Check Catalog Health</span>
                        </button>

                        <button
                          type="button"
                          disabled={savingKey !== null}
                          onClick={async () => {
                            setSavingKey('settings-export');
                            try {
                              const payload = await apiClient.exportSettings();
                              setExportedSettings(payload);
                              showNotice(
                                'ok',
                                `Exported ${Object.keys(payload.settings).length} settings (API keys excluded)`,
                              );
                            } catch (err) {
                              showNotice('err', `Export failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <Download className="w-3.5 h-3.5" />
                          <span>Export Settings (without API keys)</span>
                        </button>

                        <button
                          type="button"
                          onClick={() => setImportPanelOpen((o) => !o)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <Upload className="w-3.5 h-3.5" />
                          <span>Import Settings</span>
                        </button>
                      </div>

                      {backupResult && (
                        <div
                          data-testid="backup-result-card"
                          className="p-2.5 border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 mm-radius font-mono-tabular text-[11px] space-y-0.5"
                        >
                          <div className="text-[var(--mm-success)] font-medium">
                            {backupResult.filename}
                          </div>
                          <div className="text-[var(--mm-fg-muted)]">
                            Size: {(backupResult.compressed_bytes / 1024).toFixed(1)} KB (compressed
                            from {(backupResult.uncompressed_bytes / 1024).toFixed(1)} KB) ·{' '}
                            {backupResult.total_backups} backups kept
                          </div>
                        </div>
                      )}

                      {verifyResult && (
                        <div
                          data-testid="verify-result-card"
                          className={`p-2.5 border mm-radius text-[11px] space-y-1 ${
                            verifyResult.ok
                              ? 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10'
                              : 'border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/10'
                          }`}
                        >
                          <div className="font-medium">
                            Catalog status:{' '}
                            {verifyResult.ok ? 'Healthy' : verifyResult.integrity_status} (format v
                            {verifyResult.schema_version})
                          </div>
                          <div className="font-mono-tabular text-[var(--mm-fg-muted)]">
                            Photos &amp; videos: {verifyResult.asset_count} · Unused previews:{' '}
                            {verifyResult.orphan_proxy_count} · Missing cleaned copies:{' '}
                            {verifyResult.missing_variant_count} · Failed tasks:{' '}
                            {verifyResult.dead_letter_count}
                          </div>
                        </div>
                      )}

                      {exportedSettings && (
                        <div
                          data-testid="exported-settings-preview"
                          className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] mm-radius space-y-1.5"
                        >
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Excluded for security:{' '}
                            {exportedSettings.excluded_secrets.join(', ') || 'all API keys'}
                          </div>
                          <pre className="max-h-32 overflow-auto font-mono-tabular text-[10px] text-[var(--mm-fg)]">
                            {JSON.stringify(exportedSettings, null, 2)}
                          </pre>
                        </div>
                      )}

                      {importPanelOpen && (
                        <form
                          onSubmit={async (e) => {
                            e.preventDefault();
                            setSavingKey('settings-import');
                            try {
                              const parsed = JSON.parse(importJsonDraft) as
                                | { settings?: Record<string, string> }
                                | Record<string, string>;
                              const map =
                                'settings' in parsed &&
                                parsed.settings &&
                                typeof parsed.settings === 'object'
                                  ? parsed.settings
                                  : (parsed as Record<string, string>);
                              const res = await apiClient.importSettings(map);
                              setImportPanelOpen(false);
                              setImportJsonDraft('');
                              showNotice('ok', `Imported ${res.imported_count} settings`);
                            } catch (err) {
                              showNotice('err', `Import failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="space-y-2 p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <textarea
                            rows={4}
                            value={importJsonDraft}
                            onChange={(e) => setImportJsonDraft(e.target.value)}
                            placeholder="Paste your exported settings JSON here…"
                            aria-label="Import settings JSON"
                            className="w-full p-2 font-mono-tabular text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                          />
                          <div className="flex justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => setImportPanelOpen(false)}
                              className="px-2.5 py-1 text-[11px] text-[var(--mm-fg-muted)]"
                            >
                              Cancel
                            </button>
                            <button
                              type="submit"
                              disabled={!importJsonDraft.trim() || savingKey === 'settings-import'}
                              className="px-3 py-1 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius disabled:opacity-40"
                            >
                              Import Settings
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  </div>
                )}

                {activeTab === 6 && (
                  <div className="space-y-5" data-testid="settings-tab-remote-edge">
                    {/* S3 / Cloudflare R2 / Backblaze B2 Share Destinations */}
                    <section
                      data-testid="settings-s3-destinations-card"
                      className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius space-y-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <div className="font-semibold text-sm flex items-center gap-2 text-[var(--mm-fg)]">
                            <Server className="w-4 h-4 text-[var(--mm-accent)]" />
                            <span>S3 / Cloudflare R2 / Backblaze B2 Destinations</span>
                          </div>
                          <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                            Manage bucket credentials centrally here. Once saved, pick a
                            destination directly inside Share → Hosted Server / S3 without entering
                            keys again.
                          </p>
                        </div>
                        <button
                          type="button"
                          data-testid="settings-s3-add-toggle-btn"
                          onClick={() => setShowAddShareDest((prev) => !prev)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shrink-0"
                        >
                          <Plus className="w-3.5 h-3.5" />
                          <span>{showAddShareDest ? 'Close Form' : 'Add Destination'}</span>
                        </button>
                      </div>

                      {edgeStatus && (
                        <div
                          data-testid="settings-edge-sync-status"
                          className="px-3 py-2 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 mm-radius flex flex-wrap items-center justify-between gap-2 text-[11px]"
                        >
                          <div className="flex items-center gap-1.5 text-[var(--mm-fg)]">
                            <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                            <span>Public Share Origin:</span>
                            <code className="font-mono-tabular text-[var(--mm-accent)]">
                              {edgeStatus.public_origin}
                            </code>
                          </div>
                          <span
                            className={`px-2 py-0.5 text-[10px] font-medium rounded border ${
                              edgeStatus.oci_configured
                                ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
                                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)]'
                            }`}
                          >
                            {edgeStatus.oci_configured
                              ? `OCI Edge Configured (${edgeStatus.oci_host ?? edgeStatus.oci_shares_dir})`
                              : 'OCI Edge Not Configured'}
                          </span>
                        </div>
                      )}

                      {showAddShareDest && (
                        <form
                          data-testid="settings-s3-add-form"
                          onSubmit={(e) => void handleSaveShareDestination(e)}
                          className="p-3 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/80 mm-radius space-y-2.5"
                        >
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Destination Name
                              </span>
                              <input
                                type="text"
                                aria-label="Destination Name"
                                data-testid="settings-s3-name-input"
                                value={destName}
                                onChange={(e) => setDestName(e.target.value)}
                                placeholder="Cloudflare R2 Family"
                                className="w-full h-8 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Bucket
                              </span>
                              <input
                                type="text"
                                aria-label="S3 Bucket"
                                data-testid="settings-s3-bucket-input"
                                spellCheck={false}
                                value={destBucket}
                                onChange={(e) => setDestBucket(e.target.value)}
                                placeholder="shared-albums"
                                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Endpoint URL
                              </span>
                              <input
                                type="text"
                                aria-label="S3 Endpoint URL"
                                data-testid="settings-s3-endpoint-input"
                                spellCheck={false}
                                value={destEndpointUrl}
                                onChange={(e) => setDestEndpointUrl(e.target.value)}
                                placeholder="https://account.r2.cloudflarestorage.com"
                                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Public Base URL
                              </span>
                              <input
                                type="text"
                                aria-label="Public Base URL"
                                data-testid="settings-s3-public-url-input"
                                spellCheck={false}
                                value={destPublicBaseUrl}
                                onChange={(e) => setDestPublicBaseUrl(e.target.value)}
                                placeholder="https://albums.example.com"
                                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Region
                              </span>
                              <input
                                type="text"
                                aria-label="S3 Region"
                                data-testid="settings-s3-region-input"
                                spellCheck={false}
                                value={destRegion}
                                onChange={(e) => setDestRegion(e.target.value)}
                                placeholder="auto"
                                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                            <label className="space-y-1">
                              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                                Access Key ID
                              </span>
                              <input
                                type="text"
                                aria-label="Access Key ID"
                                data-testid="settings-s3-access-key-input"
                                spellCheck={false}
                                value={destAccessKeyId}
                                onChange={(e) => setDestAccessKeyId(e.target.value)}
                                className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                              />
                            </label>
                          </div>
                          <label className="block space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Secret Access Key
                            </span>
                            <input
                              type="password"
                              autoComplete="new-password"
                              aria-label="Secret Access Key"
                              data-testid="settings-s3-secret-key-input"
                              value={destSecretKey}
                              onChange={(e) => setDestSecretKey(e.target.value)}
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <div className="flex justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => setShowAddShareDest(false)}
                              className="px-3 py-1 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
                            >
                              Cancel
                            </button>
                            <button
                              type="submit"
                              data-testid="settings-s3-save-btn"
                              disabled={destSaving}
                              className="px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
                            >
                              {destSaving ? 'Saving…' : 'Save Destination'}
                            </button>
                          </div>
                        </form>
                      )}

                      {shareDestinationsLoading ? (
                        <div className="py-4 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
                          Loading S3 / R2 destinations…
                        </div>
                      ) : shareDestinations.length === 0 ? (
                        <div
                          data-testid="settings-s3-empty"
                          className="py-4 px-3 border border-dashed border-[var(--mm-border)] mm-radius text-center text-[var(--mm-fg-muted)]"
                        >
                          No S3 / R2 share destinations saved yet. Click{' '}
                          <span className="text-[var(--mm-fg)] font-medium">Add Destination</span>{' '}
                          to connect a Cloudflare R2, AWS S3, or Backblaze B2 bucket.
                        </div>
                      ) : (
                        <div className="space-y-1.5">
                          {shareDestinations.map((dest) => {
                            const bucket =
                              typeof dest.config?.bucket === 'string' ? dest.config.bucket : '';
                            const endpoint =
                              typeof dest.config?.endpoint_url === 'string'
                                ? dest.config.endpoint_url
                                : '';
                            const publicBase =
                              typeof dest.config?.public_base_url === 'string'
                                ? dest.config.public_base_url
                                : '';
                            return (
                              <div
                                key={dest.id}
                                data-testid={`settings-s3-dest-row-${dest.id}`}
                                className="flex items-center justify-between gap-2 px-3 py-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
                              >
                                <div className="min-w-0 space-y-0.5">
                                  <div className="font-medium text-[var(--mm-fg)] truncate">
                                    {dest.name}
                                  </div>
                                  <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate">
                                    {bucket}
                                    {bucket && endpoint ? ' · ' : ''}
                                    {endpoint}
                                    {publicBase ? ` → ${publicBase}` : ''}
                                  </div>
                                </div>
                                <button
                                  type="button"
                                  disabled={savingKey === `del-s3-${dest.id}`}
                                  aria-label={`Delete ${dest.name}`}
                                  data-testid={`settings-s3-dest-delete-${dest.id}`}
                                  onClick={() => void handleDeleteShareDestination(dest)}
                                  className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-danger)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] mm-radius shrink-0"
                                >
                                  <Trash2 className="w-3.5 h-3.5" />
                                </button>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </section>

                    <SecuritySettingsPanel />
                  </div>
                )}

                {/* TAB 8: About Mirrormere */}
                {activeTab === 7 && (
                  <div className="space-y-4" data-testid="settings-tab-about">
                    {/* Hero Card */}
                    <section className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2.5">
                          <div className="w-8 h-8 rounded-md bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/40 flex items-center justify-center shrink-0">
                            <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                          </div>
                          <div>
                            <div className="flex items-center gap-2">
                              <h3 className="text-sm font-semibold text-[var(--mm-fg)]">
                                About Mirrormere
                              </h3>
                              <span
                                data-testid="about-version-badge"
                                className="px-2 py-0.5 text-[10px] font-mono-tabular font-semibold rounded border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                              >
                                {displayVersion}
                              </span>
                            </div>
                            <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                              Local-first, privacy-respecting photo library manager &amp;
                              non-destructive darkroom studio.
                            </p>
                          </div>
                        </div>
                      </div>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                        <span className="text-[var(--mm-fg)] font-medium">
                          &copy; 2026–2027 Matt Garland
                        </span>
                        <a
                          href="mailto:mgarland@gmail.com"
                          data-testid="about-email-link"
                          className="inline-flex items-center gap-1.5 font-mono-tabular text-[var(--mm-accent)] hover:underline"
                        >
                          <Mail className="w-3.5 h-3.5 shrink-0" />
                          <span>mgarland@gmail.com</span>
                        </a>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 pt-1">
                        <a
                          href="https://github.com/MattyGPT/mirrormere"
                          target="_blank"
                          rel="noopener noreferrer"
                          data-testid="about-github-link"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius font-medium"
                        >
                          <ExternalLink className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>GitHub Repository</span>
                        </a>
                        <a
                          href="https://mirrormere.app/about"
                          target="_blank"
                          rel="noopener noreferrer"
                          data-testid="about-product-link"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius font-medium"
                        >
                          <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Product Page (mirrormere.app/about)</span>
                        </a>
                      </div>
                    </section>

                    {/* License Card */}
                    <section
                      data-testid="about-license-card"
                      className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="font-semibold text-[var(--mm-fg)]">MIT License</div>
                        <a
                          href="https://github.com/MattyGPT/mirrormere/blob/main/LICENSE"
                          target="_blank"
                          rel="noopener noreferrer"
                          data-testid="about-license-link"
                          className="inline-flex items-center gap-1 text-[11px] text-[var(--mm-accent)] hover:underline font-medium"
                        >
                          <span>View LICENSE on GitHub</span>
                          <ExternalLink className="w-3 h-3" />
                        </a>
                      </div>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] leading-relaxed">
                        Mirrormere is free and open-source software released under the{' '}
                        <span className="text-[var(--mm-fg)] font-medium">MIT License</span>. You
                        are free to use, copy, modify, merge, publish, and distribute it with
                        attribution.
                      </p>
                    </section>

                    {/* Acknowledgements */}
                    <section
                      data-testid="about-acknowledgements"
                      className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                        <Heart className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Acknowledgements</span>
                      </div>
                      <ul className="space-y-2 text-[11px] text-[var(--mm-fg-muted)] leading-relaxed">
                        <li>
                          <span className="font-semibold text-[var(--mm-fg)]">LVLY</span> by
                          Christian Reber (<span className="font-mono-tabular">MIT</span>) — 32³
                          OKLab LUTs, Auto Enhance, highlight-rolloff &amp; archival triage
                          inspiration.
                        </li>
                        <li>
                          <span className="font-semibold text-[var(--mm-fg)]">Rawmakase</span> (
                          <span className="font-mono-tabular">pch/rawmakase</span>, MIT) &amp;{' '}
                          <span className="font-semibold text-[var(--mm-fg)]">RawNIND</span> (
                          <span className="font-mono-tabular">UtNet2</span>, CC-BY-4.0) — linear
                          RAW pipeline, Bayer AI denoising, highlight feathering &amp; scopes.
                        </li>
                        <li>
                          <span className="font-semibold text-[var(--mm-fg)]">LightCraft</span> (
                          <span className="font-mono-tabular">storytold/lightcraft</span>,
                          MIT/Apache-2.0) — guided-filter log-luma tone mapping, Anscombe BM3D
                          &amp; model manifests.
                        </li>
                        <li>
                          <span className="font-semibold text-[var(--mm-fg)]">Compositor</span> (
                          <span className="font-mono-tabular">robbietilton/Compositor</span>, MIT)
                          — spot healing, guided matte refinement &amp; local MCP workflows.
                        </li>
                        <li>
                          <span className="font-semibold text-[var(--mm-fg)]">
                            Open-Source Core:
                          </span>{' '}
                          FastAPI, React, Vite, WebGL2, LibRaw (
                          <span className="font-mono-tabular">rawpy</span>), libvips (
                          <span className="font-mono-tabular">pyvips</span>), SQLite /{' '}
                          <span className="font-mono-tabular">sqlite-vec</span>, USearch, ONNX
                          Runtime, OpenCV, ReportLab, Leaflet, TanStack, Jetpack Compose, and
                          Omarchy Linux.
                        </li>
                      </ul>
                    </section>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
  );

  return (
    <>
      {isFullPage ? (
        <div
          className="h-full w-full flex flex-col bg-[var(--mm-bg-elevated)] overflow-hidden"
          data-testid="settings-view"
          data-layout="page"
        >
          {settingsPanelShell}
        </div>
      ) : (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
          role="dialog"
          aria-modal="true"
          aria-label="Settings"
          data-testid="settings-view"
          data-layout="modal"
          onClick={onClose}
        >
          {settingsPanelShell}
        </div>
      )}

      <FolderPickerModal
        open={folderPickerOpen}
        title="Choose Photo Library Folder"
        initialPath={newLibPath.trim() || undefined}
        selectLabel="Select Folder"
        onSelect={handleFolderPickerSelect}
        onClose={handleFolderPickerClose}
      />
    </>
  );
});
