import { useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cloud,
  Cpu,
  DatabaseBackup,
  Download,
  FolderOpen,
  FolderTree,
  Gauge,
  Globe,
  KeyRound,
  Palette,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
  WifiOff,
  X,
  Zap,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  BackupResultOut,
  CloudModelOption,
  CloudSpendSummaryResponse,
  GeoNamesStatusResponse,
  Library,
  LocalAiProbeResponse,
  SettingsExportPayload,
  SettingsResponse,
  VerifyHealthOut,
} from '../api/types';
import { FolderPickerModal, deriveFolderName } from '../components/FolderPickerModal';
import { type ThemeMode, useTheme } from '../theme/ThemeProvider';

interface SettingsViewProps {
  open: boolean;
  initialTab?: number;
  libraries: Library[];
  onClose: () => void;
  onLibrariesChanged: () => Promise<void> | void;
  onSettingsChanged: (settings: Record<string, string>, version: number) => void;
}

const TABS = [
  { id: 0, label: 'Libraries & Storage', icon: FolderOpen },
  { id: 1, label: 'Local AI', icon: Cpu },
  { id: 2, label: 'Cloud AI & Guardrails', icon: Cloud },
  { id: 3, label: 'Faces & Location', icon: Globe },
  { id: 4, label: 'Performance', icon: Gauge },
  { id: 5, label: 'Appearance & Data', icon: Palette },
] as const;

const REASONING_MODEL_PRESETS = ['gemini-4-neon', 'gemini-4-carbon', 'gemini-3.8-flash'];
const IMAGE_MODEL_PRESETS = ['gemini-nano-banana-3', 'gemini-3-pro-image'];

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

export function SettingsView({
  open,
  initialTab = 0,
  libraries,
  onClose,
  onLibrariesChanged,
  onSettingsChanged,
}: SettingsViewProps) {
  const { theme, mode, activeTokens, setThemeMode } = useTheme();
  const [activeTab, setActiveTab] = useState<number>(initialTab);
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [geoStatus, setGeoStatus] = useState<GeoNamesStatusResponse | null>(null);
  const [probeResult, setProbeResult] = useState<LocalAiProbeResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [probing, setProbing] = useState(false);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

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

  // Tab 3: Write-only Gemini key input (never pre-populated from API!) + Cloud Ledger + Refreshed Models
  const [apiKeyDraft, setApiKeyDraft] = useState('');
  const [budgetDraft, setBudgetDraft] = useState('10.0');
  const [cloudLedger, setCloudLedger] = useState<CloudSpendSummaryResponse | null>(null);
  const [cloudModels, setCloudModels] = useState<CloudModelOption[]>([]);
  const [testingKey, setTestingKey] = useState(false);
  const [refreshingCloudModels, setRefreshingCloudModels] = useState(false);

  // Tab 6: Ops Backup, Health & Non-Secret Settings Transfer
  const [backupResult, setBackupResult] = useState<BackupResultOut | null>(null);
  const [verifyResult, setVerifyResult] = useState<VerifyHealthOut | null>(null);
  const [exportedSettings, setExportedSettings] = useState<SettingsExportPayload | null>(null);
  const [importJsonDraft, setImportJsonDraft] = useState('');
  const [importPanelOpen, setImportPanelOpen] = useState(false);

  useEffect(() => {
    if (open) {
      setActiveTab(initialTab);
    }
  }, [open, initialTab]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setNotice(null);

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
  }, [open]);

  // Auto-probe llama-server once when opening the Local AI tab so loaded/selected status appears immediately.
  // Depend on stable primitives (hasSettingsData, loadedLlamaBaseUrl) instead of the `data` object so
  // React StrictMode double-invocations or mid-flight settings patches never drop the probe result.
  const hasSettingsData = data !== null;
  const loadedLlamaBaseUrl = data
    ? strSetting(data.settings, 'llama_base_url', 'http://127.0.0.1:1234').trim()
    : '';

  useEffect(() => {
    if (!open) {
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
  }, [open, activeTab, hasSettingsData, loadedLlamaBaseUrl]);

  if (!open) return null;

  const settings = data?.settings ?? {};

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

  const applySelectedLibraryFolder = (selectedPath: string, suggestedName?: string | null) => {
    setNewLibPath(selectedPath);
    if (!newLibName.trim()) {
      const candidate = suggestedName?.trim() || deriveFolderName(selectedPath) || '';
      if (candidate) {
        setNewLibName(candidate);
      }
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
      showNotice('ok', `Added library "${name}" (read-only)`);
    } catch (err) {
      showNotice('err', `Could not add library: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleDeleteLibrary = async (id: number, name: string) => {
    setSavingKey(`del-${id}`);
    try {
      await apiClient.deleteLibrary(id);
      await onLibrariesChanged();
      showNotice('ok', `Removed library "${name}" from catalog (source files untouched)`);
    } catch (err) {
      showNotice('err', `Could not remove library: ${String(err)}`);
    } finally {
      setSavingKey(null);
    }
  };

  const handleScanLibrary = async (id: number, name: string) => {
    setSavingKey(`scan-${id}`);
    try {
      await apiClient.scanLibrary(id);
      showNotice('ok', `Queued non-destructive scan for "${name}"`);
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
        showNotice('ok', `Connected to llama-server (${res.models.length} models detected)`);
      } else {
        showNotice('err', res.error || 'llama-server is unreachable');
      }
    } catch (err) {
      showNotice('err', `Probe error: ${String(err)}`);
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
      'Applied — Local VLM tagging active (qwen/qwen3.5-4b overnight preset)',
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
      setData((prev) =>
        prev
          ? {
              ...prev,
              secrets: { ...prev.secrets, gemini_api_key: status },
            }
          : prev,
      );
      showNotice('ok', 'Gemini API key saved securely to OS keyring (write-only)');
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
      setData((prev) =>
        prev
          ? {
              ...prev,
              secrets: { ...prev.secrets, gemini_api_key: status },
            }
          : prev,
      );
      showNotice('ok', 'Gemini API key cleared');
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
  const reasoningModel = strSetting(settings, 'cloud_model_reasoning', 'gemini-4-neon');
  const imageModel = strSetting(settings, 'cloud_model_image', 'gemini-nano-banana-3');
  const faceThreads = Number(strSetting(settings, 'face_cpu_threads', '4')) || 4;
  const faceAutoAssign = Number(strSetting(settings, 'face_auto_assign_threshold', '0.62')) || 0.62;
  const faceSuggest = Number(strSetting(settings, 'face_suggest_threshold', '0.52')) || 0.52;
  const faceMinMargin = Number(strSetting(settings, 'face_min_margin', '0.06')) || 0.06;
  const faceDetMinScore = Number(strSetting(settings, 'face_det_min_score', '0.60')) || 0.6;
  const vlmMissingGps = boolSetting(settings, 'vlm_infer_missing_gps', true);
  const perfProfile = strSetting(settings, 'performance_profile', 'auto');
  const pauseOnBattery = boolSetting(settings, 'pause_on_battery', true);
  const omarchySync = boolSetting(settings, 'omarchy_theme_sync', true);
  const secretState = data?.secrets.gemini_api_key ?? { configured: false, hint: null };
  const hw = data?.hardware_profile;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Settings"
      data-testid="settings-view"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl h-[min(740px,90vh)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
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
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Settings"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-4 h-4" />
          </button>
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
            aria-label="Settings sections"
            className="w-52 shrink-0 border-r border-[var(--mm-border)] bg-[var(--mm-bg)]/55 p-2 space-y-1 overflow-y-auto"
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
                  onClick={() => setActiveTab(tab.id)}
                  className={`w-full flex items-center gap-2 px-2.5 py-2 text-xs font-medium mm-radius text-left transition-colors ${
                    active
                      ? 'bg-[var(--mm-accent)]/18 text-[var(--mm-accent)] border border-[var(--mm-accent)]/40'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)]/60 border border-transparent'
                  }`}
                >
                  <Icon className="w-3.5 h-3.5 shrink-0" />
                  <span className="truncate">{tab.label}</span>
                </button>
              );
            })}
          </nav>

          {/* Tab Panel Content */}
          <div className="flex-1 overflow-y-auto p-5 text-xs space-y-5">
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
                        <h3 className="text-sm font-semibold">Photo Libraries (Read-Only)</h3>
                        <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                          Pick a photo folder visually with Browse (or type/paste a path).
                          Mirrormere opens source folders strictly read-only — proxies, catalog DB,
                          and shadow XMPs live in app directories.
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
                                  <span className="px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-[var(--mm-success)]">
                                    READ-ONLY
                                  </span>
                                  {lib.asset_count !== undefined && (
                                    <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                                      {lib.asset_count.toLocaleString()} assets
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
                                              ? `Opt-in in-place XMP enabled for "${lib.name}" (originals stay read-only)`
                                              : `Locked in-place XMP off for "${lib.name}"`,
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
                                    Off by default so this folder stays 100% untouched. Enable only
                                    if you want Mirrormere to export .xmp sidecar files (ratings,
                                    tags, crops &amp; edits for Lightroom, Darktable, or DxO)
                                    directly alongside your photos—original image files are still
                                    never modified.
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
                      <h3 className="text-sm font-semibold">Proxy Cache & XMP Export</h3>

                      <div className="flex items-center justify-between gap-4 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
                        <div>
                          <div className="font-medium">Proxy Cache LRU Cap</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            WebP grid/loupe proxies cached in XDG cache directory.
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
                              void patchSettings(
                                { proxy_cache_max_gib: e.target.value },
                                `Proxy cache cap set to ${e.target.value} GiB`,
                              )
                            }
                            aria-label="Proxy cache cap GiB"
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
                            <div className="font-medium">XMP Export Policy</div>
                            <div className="text-[11px] text-[var(--mm-fg-muted)]">
                              Default <code className="font-mono-tabular">export_bundle</code> never
                              writes inside your photo library.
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
                                  `XMP export policy set to ${next}`,
                                );
                              }
                            }}
                            className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          >
                            <option value="export_bundle">export_bundle (Default, Immutable)</option>
                            <option value="sidecar_tree">sidecar_tree (Separate Folder)</option>
                            <option value="in_place">in_place (Opt-In Only)</option>
                          </select>
                        </div>

                        {confirmInPlaceXmp && (
                          <div className="p-2.5 border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius flex items-center justify-between gap-2">
                            <span className="text-[11px]">
                              Confirm enabling in-place XMP sidecars? Originals remain untouched,
                              but .xmp files will be written alongside them on export.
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
                                    'Enabled opt-in in_place XMP export mode',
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
                      <h3 className="text-sm font-semibold">Local AI (llama-server)</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Connects to your local llama-server router with polite 1-slot concurrency.
                      </p>
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <label className="block space-y-1">
                        <span className="text-[11px] text-[var(--mm-fg-muted)]">
                          llama-server Base URL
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
                                'Updated llama-server URL',
                              )
                            }
                            className="px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                          >
                            Save URL
                          </button>
                          <button
                            type="button"
                            disabled={probing}
                            onClick={() => void handleProbeLlama()}
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                          >
                            <RefreshCw className={`w-3.5 h-3.5 ${probing ? 'animate-spin' : ''}`} />
                            <span>Test & Refresh Models</span>
                          </button>
                        </div>
                      </label>

                      {!probeResult && autoProbing && (
                        <div className="pt-2 border-t border-[var(--mm-border)]/70 text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
                          Probing llama-server models…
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
                                ? `Reachable — ${probeResult.models.length} models`
                                : `Unreachable: ${probeResult.error ?? 'Connection refused'}`}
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
                          <div className="font-medium">Backfill Policy</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Default <code className="font-mono-tabular">prefer_loaded_vision</code>{' '}
                            avoids evicting your active interactive model.
                          </div>
                        </div>
                        <select
                          aria-label="Backfill policy"
                          value={vlmPolicy === 'pinned_model' ? 'pinned' : vlmPolicy}
                          onChange={(e) =>
                            void patchSettings(
                              { vlm_backfill_policy: e.target.value },
                              `Backfill policy set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="prefer_loaded_vision">prefer_loaded_vision (Default)</option>
                          <option value="fast_overnight">fast_overnight (qwen/qwen3.5-4b)</option>
                          <option value="pinned">pinned</option>
                        </select>
                      </div>

                      <label className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60 cursor-pointer">
                        <div>
                          <div className="font-medium">Allow Automatic Model Swap</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Off by default so Mirrormere never evicts your loaded model under
                            --models-max 1.
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={allowModelSwap}
                          onChange={(e) =>
                            void patchSettings(
                              { vlm_allow_model_swap: String(e.target.checked) },
                              `allow_model_swap set to ${e.target.checked}`,
                            )
                          }
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60 flex items-center justify-between gap-3">
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="font-medium">Fast Overnight Backfill Preset</span>
                            {isOvernightPresetActive && (
                              <span
                                data-testid="overnight-preset-active-badge"
                                className="px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
                              >
                                Active
                              </span>
                            )}
                          </div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            1-click switch to <code className="font-mono-tabular">qwen/qwen3.5-4b</code>{' '}
                            (fits wholly in 8 GiB VRAM for high-speed overnight tagging).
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
                              <span>Applied — Local VLM tagging active</span>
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
                  </div>
                )}

                {/* TAB 3: Cloud AI & Guardrails */}
                {activeTab === 2 && (
                  <div className="space-y-4" data-testid="settings-tab-cloud">
                    <div>
                      <h3 className="text-sm font-semibold">Cloud AI & Guardrails</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Cloud calls are strictly opt-in, EXIF-stripped, and guarded by Offline Mode
                        and monthly spend limits.
                      </p>
                    </div>

                    {/* Global Offline Mode */}
                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div className="flex items-center gap-2.5">
                        <WifiOff className="w-4 h-4 text-[var(--mm-warning)] shrink-0" />
                        <div>
                          <div className="font-medium">Global Offline Mode</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Immediately halts the cloud_optin lane and blocks all outbound cloud API
                            requests.
                          </div>
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        aria-label="Global Offline Mode"
                        checked={offlineMode}
                        onChange={(e) =>
                          void patchSettings(
                            { offline_mode: String(e.target.checked) },
                            e.target.checked
                              ? 'Offline Mode enabled — cloud AI halted'
                              : 'Offline Mode disabled',
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-warning)]"
                      />
                    </label>

                    {/* Write-Only Gemini API Key */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2.5">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-1.5 font-medium">
                          <KeyRound className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Gemini API Key (Write-Only)</span>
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
                            ? `Configured (${secretState.hint ?? '••••'})`
                            : 'Not configured'}
                        </span>
                      </div>

                      <p className="text-[11px] text-[var(--mm-fg-muted)]">
                        Stored in your OS keyring. The backend never returns the plaintext key to
                        the UI.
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

                    {/* Modern Model Presets */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-2 pb-2 border-b border-[var(--mm-border)]/60">
                        <span className="font-medium">Cloud Models</span>
                        <button
                          type="button"
                          disabled={refreshingCloudModels}
                          onClick={async () => {
                            setRefreshingCloudModels(true);
                            try {
                              const res = await apiClient.refreshCloudModels();
                              setCloudModels(res.models ?? []);
                              showNotice('ok', `Loaded ${res.models.length} available cloud models`);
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
                          <span>Refresh Available Models</span>
                        </button>
                      </div>

                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="font-medium">Reasoning / Critique / Burst Model</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Modern Gemini 4 & 3.8 Flash presets.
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
                              `Cloud reasoning model set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="gemini-4-neon">gemini-4-neon (Default)</option>
                          <option value="gemini-4-carbon">gemini-4-carbon (Flagship)</option>
                          <option value="gemini-3.8-flash">gemini-3.8-flash (Fast/Low-Cost)</option>
                          {cloudModels
                            .filter(
                              (m) =>
                                m.supports_vision && !REASONING_MODEL_PRESETS.includes(m.id),
                            )
                            .map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.id}
                              </option>
                            ))}
                        </select>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Generative Cleanup Model</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            On-demand non-destructive variants saved outside photo folders.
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
                              `Generative model set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="gemini-nano-banana-3">gemini-nano-banana-3 (Default)</option>
                          <option value="gemini-3-pro-image">gemini-3-pro-image</option>
                          {cloudModels
                            .filter(
                              (m) =>
                                m.supports_image_gen && !IMAGE_MODEL_PRESETS.includes(m.id),
                            )
                            .map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.id}
                              </option>
                            ))}
                        </select>
                      </div>

                      <div className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60">
                        <div>
                          <div className="font-medium">Monthly USD Budget Cap</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Hard cap enforced before dispatching any cloud job.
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
                            aria-label="Monthly USD budget cap"
                            className="w-20 px-2 py-1 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          />
                          <button
                            type="button"
                            onClick={() =>
                              void patchSettings(
                                { cloud_monthly_budget_usd: budgetDraft },
                                `Monthly budget cap set to $${budgetDraft}`,
                              )
                            }
                            className="px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                          >
                            Save
                          </button>
                        </div>
                      </div>
                    </div>

                    {/* Monthly Spend & Usage Ledger */}
                    <div
                      data-testid="cloud-spend-ledger"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div className="flex items-center justify-between">
                        <div className="font-medium">
                          Monthly Spend &amp; Usage Ledger
                          {cloudLedger?.month_utc ? ` (${cloudLedger.month_utc})` : ''}
                        </div>
                        {cloudLedger && (
                          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                            ${cloudLedger.monthly_spent_usd.toFixed(4)} / $
                            {cloudLedger.monthly_budget_usd.toFixed(2)} · {cloudLedger.total_calls}{' '}
                            calls ({cloudLedger.blocked_calls} blocked)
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
                              No cloud API usage recorded this month.
                            </p>
                          ) : (
                            <div className="overflow-x-auto">
                              <table className="w-full text-left font-mono-tabular text-[11px] border-collapse">
                                <thead>
                                  <tr className="border-b border-[var(--mm-border)] text-[10px] text-[var(--mm-fg-muted)]">
                                    <th className="py-1 pr-2">Time</th>
                                    <th className="py-1 pr-2">Operation</th>
                                    <th className="py-1 pr-2">Model</th>
                                    <th className="py-1 pr-2">Tokens</th>
                                    <th className="py-1 pr-2">Proxy</th>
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
                                      <td className="py-1 pr-2 text-[var(--mm-fg-muted)]">
                                        {entry.created_at.replace('T', ' ').slice(0, 16)}
                                      </td>
                                      <td className="py-1 pr-2">{entry.operation_type}</td>
                                      <td className="py-1 pr-2">{entry.model_id}</td>
                                      <td className="py-1 pr-2 text-[var(--mm-fg-muted)]">
                                        {entry.input_tokens ?? 0}/{entry.output_tokens ?? 0}
                                      </td>
                                      <td className="py-1 pr-2 text-[var(--mm-fg-muted)]">
                                        {entry.proxy_width && entry.proxy_height
                                          ? `${entry.proxy_width}×${entry.proxy_height}`
                                          : '—'}
                                      </td>
                                      <td className="py-1 pr-2">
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
                                          {entry.status}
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
                      <h3 className="text-sm font-semibold">Faces & Offline Location</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        InsightFace runs strictly on CPU ONNX (0 MiB VRAM) and GeoNames resolves
                        GPS coordinates offline in &lt;1ms.
                      </p>
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-4">
                        <div>
                          <div className="font-medium">InsightFace CPU Thread Budget</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Bounded CPU threads for SCRFD + ArcFace (never touches GPU VRAM).
                          </div>
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <input
                            type="range"
                            min={1}
                            max={Math.max(4, hw?.cpu_cores ?? 16)}
                            value={faceThreads}
                            onChange={(e) =>
                              void patchSettings(
                                { face_cpu_threads: e.target.value },
                                `InsightFace CPU thread budget set to ${e.target.value}`,
                              )
                            }
                            aria-label="InsightFace CPU thread budget"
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
                            <span className="text-[var(--mm-fg-muted)]">Auto-Assign Similarity</span>
                            <span className="font-mono-tabular">{faceAutoAssign.toFixed(2)}</span>
                          </div>
                          <input
                            type="range"
                            min={0.45}
                            max={0.85}
                            step={0.01}
                            value={faceAutoAssign}
                            onChange={(e) =>
                              void patchSettings(
                                { face_auto_assign_threshold: e.target.value },
                                `Auto-assign threshold set to ${e.target.value}`,
                              )
                            }
                            aria-label="Face auto-assign threshold"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="text-[var(--mm-fg-muted)]">Suggest Similarity</span>
                            <span className="font-mono-tabular">{faceSuggest.toFixed(2)}</span>
                          </div>
                          <input
                            type="range"
                            min={0.35}
                            max={0.75}
                            step={0.01}
                            value={faceSuggest}
                            onChange={(e) =>
                              void patchSettings(
                                { face_suggest_threshold: e.target.value },
                                `Suggest threshold set to ${e.target.value}`,
                              )
                            }
                            aria-label="Face suggest threshold"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="text-[var(--mm-fg-muted)]">Min Distinct-Person Margin</span>
                            <span className="font-mono-tabular">{faceMinMargin.toFixed(2)}</span>
                          </div>
                          <input
                            type="range"
                            min={0.01}
                            max={0.2}
                            step={0.01}
                            value={faceMinMargin}
                            onChange={(e) =>
                              void patchSettings(
                                { face_min_margin: e.target.value },
                                `Minimum face margin set to ${e.target.value}`,
                              )
                            }
                            aria-label="Face minimum margin"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>

                        <label className="space-y-1">
                          <div className="flex justify-between text-[11px]">
                            <span className="text-[var(--mm-fg-muted)]">Detection Min Score</span>
                            <span className="font-mono-tabular">{faceDetMinScore.toFixed(2)}</span>
                          </div>
                          <input
                            type="range"
                            min={0.3}
                            max={0.9}
                            step={0.02}
                            value={faceDetMinScore}
                            onChange={(e) =>
                              void patchSettings(
                                { face_det_min_score: e.target.value },
                                `Face detection min score set to ${e.target.value}`,
                              )
                            }
                            aria-label="Face detection min score"
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                      </div>

                      <div className="pt-2 border-t border-[var(--mm-border)]/60 flex items-center justify-between gap-3">
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Run deterministic Chinese Whispers clustering over unassigned faces.
                        </div>
                        <button
                          type="button"
                          disabled={savingKey === 'recluster'}
                          onClick={async () => {
                            setSavingKey('recluster');
                            try {
                              const res = await apiClient.reclusterFaces();
                              showNotice('ok', `Face re-clustering ${res.status}`);
                            } catch (err) {
                              showNotice('err', `Re-cluster failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 font-medium mm-radius shrink-0"
                        >
                          <RefreshCw className={`w-3.5 h-3.5 ${savingKey === 'recluster' ? 'animate-spin' : ''}`} />
                          <span>Re-cluster Faces Now</span>
                        </button>
                      </div>
                    </div>

                    {/* GeoNames Status Card */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-1.5 font-medium">
                          <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Offline GeoNames Database</span>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border ${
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
                            {geoStatus?.installed ? 'INSTALLED' : 'NOT INSTALLED'}
                          </span>
                          <span
                            className={`px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border ${
                              geoStatus?.has_landmarks
                                ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                                : 'border-[var(--mm-border)] text-[var(--mm-fg-muted)]'
                            }`}
                          >
                            --enrich-landmarks: {geoStatus?.has_landmarks ? 'ENABLED' : 'OFF'}
                          </span>
                        </div>
                      </div>

                      <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] space-y-0.5">
                        <div>
                          Places indexed:{' '}
                          <span className="text-[var(--mm-fg)]">
                            {(geoStatus?.place_count ?? 0).toLocaleString()}
                          </span>
                        </div>
                        {geoStatus?.path && <div className="truncate">Path: {geoStatus.path}</div>}
                      </div>
                    </div>

                    <label className="flex items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius cursor-pointer">
                      <div>
                        <div className="font-medium">VLM Visual Location Fallback (Missing GPS Only)</div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          Only infers location when EXIF GPS is absent; never overwrites GPS or
                          manual overrides.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        checked={vlmMissingGps}
                        onChange={(e) =>
                          void patchSettings(
                            { vlm_infer_missing_gps: String(e.target.checked) },
                            `VLM missing-GPS fallback set to ${e.target.checked}`,
                          )
                        }
                        className="w-4 h-4 accent-[var(--mm-accent)]"
                      />
                    </label>
                  </div>
                )}

                {/* TAB 5: Performance & Hardware */}
                {activeTab === 4 && (
                  <div className="space-y-4" data-testid="settings-tab-performance">
                    <div>
                      <h3 className="text-sm font-semibold">Performance & Hardware</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Detected host hardware profile and live worker resource controls.
                      </p>
                    </div>

                    {hw && (
                      <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 font-mono-tabular">
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">CPU CORES</div>
                          <div className="text-sm font-semibold mt-0.5">{hw.cpu_cores}</div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">RAM</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.ram_gib.toFixed(1)} GiB
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius col-span-2 sm:col-span-1">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">GPU</div>
                          <div className="text-xs font-semibold mt-1 truncate" title={hw.gpu_name ?? 'None'}>
                            {hw.gpu_name ?? 'CPU Only'}
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">VRAM</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.vram_mib ? `${hw.vram_mib} MiB` : '—'}
                          </div>
                        </div>
                        <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius">
                          <div className="text-[10px] text-[var(--mm-fg-muted)]">DISK FREE</div>
                          <div className="text-sm font-semibold mt-0.5">
                            {hw.disk_free_gib.toFixed(0)} GiB
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <div className="flex items-center justify-between gap-3">
                        <div>
                          <div className="font-medium">Concurrency Profile</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Auto-scales lane concurrency to your CPU/RAM/VRAM budget.
                          </div>
                        </div>
                        <select
                          aria-label="Concurrency profile"
                          value={perfProfile}
                          onChange={(e) =>
                            void patchSettings(
                              { performance_profile: e.target.value },
                              `Performance profile set to ${e.target.value}`,
                            )
                          }
                          className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                        >
                          <option value="auto">Auto-Detected</option>
                          <option value="balanced">Balanced</option>
                          <option value="quiet">Quiet / Low-Heat</option>
                          <option value="overnight">Overnight Max</option>
                          <option value="custom">Custom</option>
                        </select>
                      </div>

                      <label className="flex items-center justify-between gap-3 pt-2 border-t border-[var(--mm-border)]/60 cursor-pointer">
                        <div>
                          <div className="font-medium">Auto-Pause Heavy Lanes on Battery</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Automatically pauses bulk VLM and face indexing when AC power is
                            disconnected.
                          </div>
                        </div>
                        <input
                          type="checkbox"
                          checked={pauseOnBattery}
                          onChange={(e) =>
                            void patchSettings(
                              { pause_on_battery: String(e.target.checked) },
                              `Battery auto-pause set to ${e.target.checked}`,
                            )
                          }
                          className="w-4 h-4 accent-[var(--mm-accent)]"
                        />
                      </label>
                    </div>
                  </div>
                )}

                {/* TAB 6: Appearance */}
                {activeTab === 5 && (
                  <div className="space-y-4" data-testid="settings-tab-appearance">
                    <div>
                      <h3 className="text-sm font-semibold">Appearance & Omarchy Theme Sync</h3>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                        Live-follows <code className="font-mono-tabular">colors.toml</code> over SSE
                        with Tokyo Night dark fallback.
                      </p>
                    </div>

                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3">
                      <label className="flex items-center justify-between gap-3 cursor-pointer">
                        <div>
                          <div className="font-medium">Live Omarchy colors.toml Theme Sync</div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            Active source: <code className="font-mono-tabular">{theme.source}</code>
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
                                : 'Switched to static dark theme',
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

                    {/* Theme Token Swatch Preview */}
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2.5">
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-1.5 font-medium">
                          <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Active CSS Tokens</span>
                        </div>
                        <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          radius: {activeTokens.radius_px}px
                        </span>
                      </div>

                      <div className="grid grid-cols-3 sm:grid-cols-5 gap-2">
                        {(
                          [
                            ['bg', activeTokens.bg],
                            ['bg_elevated', activeTokens.bg_elevated],
                            ['fg', activeTokens.fg],
                            ['fg_muted', activeTokens.fg_muted],
                            ['accent', activeTokens.accent],
                            ['border', activeTokens.border],
                            ['success', activeTokens.success],
                            ['warning', activeTokens.warning],
                            ['danger', activeTokens.danger],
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
                            <div className="font-mono-tabular text-[10px] truncate">{name}</div>
                            <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                              {hex}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Catalog Backup, Integrity & Non-Secret Settings Transfer */}
                    <div
                      data-testid="settings-ops-backup-card"
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-3"
                    >
                      <div className="flex items-center gap-1.5 font-medium">
                        <DatabaseBackup className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Catalog Backup, Integrity &amp; Settings Transfer</span>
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
                              showNotice('ok', `Online zstd backup created: ${res.filename}`);
                            } catch (err) {
                              showNotice('err', `Backup failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                        >
                          <DatabaseBackup className="w-3.5 h-3.5" />
                          <span>Create Online Backup (zstd)</span>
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
                                `Catalog verify: ${res.integrity_status}`,
                              );
                            } catch (err) {
                              showNotice('err', `Verify failed: ${String(err)}`);
                            } finally {
                              setSavingKey(null);
                            }
                          }}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <ShieldCheck className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                          <span>Verify Catalog Integrity</span>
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
                                `Exported ${Object.keys(payload.settings).length} non-secret settings`,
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
                          <span>Export Non-Secret Settings JSON</span>
                        </button>

                        <button
                          type="button"
                          onClick={() => setImportPanelOpen((o) => !o)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                        >
                          <Upload className="w-3.5 h-3.5" />
                          <span>Import Settings JSON</span>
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
                            Compressed: {(backupResult.compressed_bytes / 1024).toFixed(1)} KB (from{' '}
                            {(backupResult.uncompressed_bytes / 1024).toFixed(1)} KB) · Retained:{' '}
                            {backupResult.total_backups}
                          </div>
                        </div>
                      )}

                      {verifyResult && (
                        <div
                          data-testid="verify-result-card"
                          className={`p-2.5 border mm-radius font-mono-tabular text-[11px] space-y-1 ${
                            verifyResult.ok
                              ? 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10'
                              : 'border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/10'
                          }`}
                        >
                          <div className="font-medium">
                            Integrity: {verifyResult.integrity_status} (schema v
                            {verifyResult.schema_version})
                          </div>
                          <div className="text-[var(--mm-fg-muted)]">
                            Assets: {verifyResult.asset_count} · Orphan proxies:{' '}
                            {verifyResult.orphan_proxy_count} · Missing variants:{' '}
                            {verifyResult.missing_variant_count} · Dead-letter:{' '}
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
                            Secrets excluded: {exportedSettings.excluded_secrets.join(', ') || 'all API keys'}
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
                              showNotice(
                                'ok',
                                `Imported ${res.imported_count} settings (v${res.settings_version})`,
                              );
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
                            placeholder='Paste exported JSON (e.g. {"settings": {"performance_profile": "balanced"}})'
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
                              Apply Import
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      <FolderPickerModal
        open={folderPickerOpen}
        title="Choose Photo Library Folder"
        initialPath={newLibPath.trim() || undefined}
        selectLabel="Select Folder"
        onSelect={(selectedPath, suggestedName) => {
          applySelectedLibraryFolder(selectedPath, suggestedName);
          setFolderPickerOpen(false);
        }}
        onClose={() => setFolderPickerOpen(false)}
      />
    </div>
  );
}
