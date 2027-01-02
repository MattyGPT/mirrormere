import { memo, useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Download,
  HardDrive,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  WifiOff,
} from 'lucide-react';
import { studioApi } from '../api/studio';
import type {
  LocalModelOut,
  ModelVerifyItemOut,
  ModelsVerifyResponse,
} from '../api/types';

export interface ModelsManagerPanelProps {
  offlineMode?: boolean;
  onModelsChanged?: () => void;
}

interface CategoryGroupMeta {
  key: string;
  label: string;
  order: number;
}

const KNOWN_CATEGORY_DEFS: Array<{
  key: string;
  label: string;
  aliases: string[];
}> = [
  {
    key: 'denoise',
    label: 'RAW AI Denoise',
    aliases: ['denoise', 'raw_denoise', 'raw-denoise', 'raw ai denoise'],
  },
  {
    key: 'masks',
    label: 'Segmentation & Masks',
    aliases: ['masks', 'mask', 'segmentation', 'segmentation & masks'],
  },
  {
    key: 'faces',
    label: 'Faces',
    aliases: ['faces', 'face', 'face_recognition'],
  },
  {
    key: 'pets',
    label: 'Pets',
    aliases: ['pets', 'pet', 'pet_reid'],
  },
  {
    key: 'embeddings',
    label: 'Embeddings',
    aliases: ['embeddings', 'embedding', 'vision', 'clip', 'visual_embed'],
  },
];

function resolveCategoryMeta(rawCategory: string): CategoryGroupMeta {
  const normalized = (rawCategory ?? '').trim().toLowerCase();
  const idx = KNOWN_CATEGORY_DEFS.findIndex(
    (def) => def.key === normalized || def.aliases.includes(normalized),
  );
  if (idx >= 0) {
    const def = KNOWN_CATEGORY_DEFS[idx]!;
    return { key: def.key, label: def.label, order: idx };
  }
  const fallbackLabel = normalized
    ? normalized
        .replace(/[_-]+/g, ' ')
        .replace(/\b\w/g, (ch) => ch.toUpperCase())
    : 'Other Models';
  return {
    key: normalized || 'other',
    label: fallbackLabel,
    order: KNOWN_CATEGORY_DEFS.length + 1,
  };
}

function formatModelSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function shortHash(hash: string | null | undefined): string | null {
  if (!hash) return null;
  const trimmed = hash.trim();
  if (!trimmed) return null;
  return trimmed.length > 14 ? `${trimmed.slice(0, 12)}…` : trimmed;
}

async function copyText(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to textarea fallback
    }
  }
  if (typeof document !== 'undefined') {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    try {
      const ok = document.execCommand('copy');
      document.body.removeChild(el);
      return ok;
    } catch {
      document.body.removeChild(el);
      return false;
    }
  }
  return false;
}

export const ModelsManagerPanel = memo(function ModelsManagerPanel({
  offlineMode = false,
  onModelsChanged,
}: ModelsManagerPanelProps) {
  const [models, setModels] = useState<LocalModelOut[]>([]);
  const [apiOfflineMode, setApiOfflineMode] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<{ tone: 'ok' | 'err'; text: string } | null>(
    null,
  );
  const [busyModelId, setBusyModelId] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<'install' | 'remove' | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [verifyReport, setVerifyReport] = useState<ModelsVerifyResponse | null>(null);
  const [verifyById, setVerifyById] = useState<Record<string, ModelVerifyItemOut>>({});

  // Local MCP Server snippet options
  const [mcpAllowEdits, setMcpAllowEdits] = useState(false);
  const [mcpCopied, setMcpCopied] = useState(false);

  const effectiveOfflineMode = Boolean(offlineMode || apiOfflineMode);

  const fetchModels = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await studioApi.listLocalModels();
      setModels(Array.isArray(res?.models) ? res.models : []);
      setApiOfflineMode(Boolean(res?.offline_mode));
    } catch (err) {
      setLoadError(`Could not load local AI models: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadError(null);
    studioApi
      .listLocalModels()
      .then((res) => {
        if (!active) return;
        setModels(Array.isArray(res?.models) ? res.models : []);
        setApiOfflineMode(Boolean(res?.offline_mode));
      })
      .catch((err) => {
        if (!active) return;
        setLoadError(`Could not load local AI models: ${String(err)}`);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const groupedModels = useMemo(() => {
    const map = new Map<
      string,
      { meta: CategoryGroupMeta; items: LocalModelOut[] }
    >();
    for (const model of models) {
      const meta = resolveCategoryMeta(model.category);
      const existing = map.get(meta.key);
      if (existing) {
        existing.items.push(model);
      } else {
        map.set(meta.key, { meta, items: [model] });
      }
    }
    return Array.from(map.values()).sort((a, b) => {
      if (a.meta.order !== b.meta.order) return a.meta.order - b.meta.order;
      return a.meta.label.localeCompare(b.meta.label);
    });
  }, [models]);

  const installedCount = useMemo(
    () => models.filter((m) => m.installed).length,
    [models],
  );
  const installedBytes = useMemo(
    () =>
      models.reduce(
        (sum, m) => sum + (m.installed ? (m.installed_size_bytes ?? m.size_bytes) : 0),
        0,
      ),
    [models],
  );

  const handleInstall = async (model: LocalModelOut) => {
    if (effectiveOfflineMode) return;
    setBusyModelId(model.id);
    setBusyAction('install');
    setActionNotice(null);
    try {
      const updated = await studioApi.installLocalModel(model.id);
      setModels((prev) => prev.map((m) => (m.id === model.id ? updated : m)));
      setVerifyById((prev) => {
        if (!(model.id in prev)) return prev;
        const next = { ...prev };
        delete next[model.id];
        return next;
      });
      setActionNotice({
        tone: 'ok',
        text: `Installed ${updated.name} (${formatModelSize(updated.installed_size_bytes ?? updated.size_bytes)})`,
      });
      onModelsChanged?.();
    } catch (err) {
      setActionNotice({
        tone: 'err',
        text: `Install failed for ${model.name}: ${String(err)}`,
      });
    } finally {
      setBusyModelId(null);
      setBusyAction(null);
    }
  };

  const handleRemove = async (model: LocalModelOut) => {
    setBusyModelId(model.id);
    setBusyAction('remove');
    setActionNotice(null);
    try {
      const res = await studioApi.removeLocalModel(model.id);
      setModels((prev) =>
        prev.map((m) =>
          m.id === model.id
            ? {
                ...m,
                installed: false,
                installed_path: null,
                installed_size_bytes: null,
                installed_sha256: null,
                verified: null,
              }
            : m,
        ),
      );
      setVerifyById((prev) => {
        if (!(model.id in prev)) return prev;
        const next = { ...prev };
        delete next[model.id];
        return next;
      });
      setActionNotice({
        tone: 'ok',
        text: `Removed ${model.name}${res.freed_bytes > 0 ? ` (freed ${formatModelSize(res.freed_bytes)})` : ''}`,
      });
      onModelsChanged?.();
    } catch (err) {
      setActionNotice({
        tone: 'err',
        text: `Remove failed for ${model.name}: ${String(err)}`,
      });
    } finally {
      setBusyModelId(null);
      setBusyAction(null);
    }
  };

  const handleVerifyAll = async () => {
    setVerifying(true);
    setActionNotice(null);
    try {
      const report = await studioApi.verifyLocalModels();
      setVerifyReport(report);
      const nextMap: Record<string, ModelVerifyItemOut> = {};
      for (const item of report.results ?? []) {
        nextMap[item.id] = item;
      }
      setVerifyById(nextMap);
      setModels((prev) =>
        prev.map((m) => {
          const item = nextMap[m.id];
          if (!item) return m;
          const isCorrupt = !item.valid || item.status === 'corrupt' || item.status === 'mismatch';
          const isUnverified =
            item.status === 'unverified' || item.status === 'no_expected_hash';
          return {
            ...m,
            installed_sha256: item.actual_sha256 ?? m.installed_sha256,
            verified: isCorrupt ? false : isUnverified ? null : item.valid,
          };
        }),
      );
    } catch (err) {
      setActionNotice({
        tone: 'err',
        text: `Integrity verification failed: ${String(err)}`,
      });
    } finally {
      setVerifying(false);
    }
  };

  const mcpSnippet = useMemo(
    () =>
      JSON.stringify(
        {
          mcpServers: {
            mirrormere: {
              command: 'mirrormere',
              args: mcpAllowEdits ? ['mcp', '--allow-edits'] : ['mcp'],
            },
          },
        },
        null,
        2,
      ),
    [mcpAllowEdits],
  );

  const handleCopyMcpSnippet = async () => {
    const ok = await copyText(mcpSnippet);
    if (ok) {
      setMcpCopied(true);
      window.setTimeout(() => setMcpCopied(false), 2000);
    }
  };

  const renderVerificationBadge = (model: LocalModelOut) => {
    if (!model.installed) {
      return (
        <span
          data-testid={`model-verify-badge-${model.id}`}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]"
        >
          <span>Not Installed</span>
        </span>
      );
    }

    const verifyItem = verifyById[model.id];
    const isCorrupt =
      model.verified === false ||
      (verifyItem !== undefined &&
        (!verifyItem.valid ||
          verifyItem.status === 'corrupt' ||
          verifyItem.status === 'mismatch'));

    if (isCorrupt) {
      return (
        <span
          data-testid={`model-verify-badge-${model.id}`}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-semibold rounded border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]"
        >
          <ShieldAlert className="w-3 h-3 shrink-0" />
          <span>Corrupt (SHA-256 Mismatch)</span>
        </span>
      );
    }

    const isVerified =
      model.verified === true ||
      (verifyItem !== undefined &&
        verifyItem.valid &&
        verifyItem.status !== 'unverified' &&
        verifyItem.status !== 'no_expected_hash');

    if (isVerified) {
      return (
        <span
          data-testid={`model-verify-badge-${model.id}`}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-semibold rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
        >
          <ShieldCheck className="w-3 h-3 shrink-0" />
          <span>SHA-256 Verified</span>
        </span>
      );
    }

    return (
      <span
        data-testid={`model-verify-badge-${model.id}`}
        className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]"
      >
        <CheckCircle2 className="w-3 h-3 shrink-0" />
        <span>Installed · Unverified</span>
      </span>
    );
  };

  return (
    <div className="space-y-4" data-testid="models-manager-panel">
      {/* Header & Verify All Integrity Toolbar */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4 className="text-sm font-semibold text-[var(--mm-fg)]">
            Local ONNX AI Models (SHA-256 Verified)
          </h4>
          <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
            Download optional on-device models for RAW AI denoise, local masks, face &amp; pet
            recognition, and semantic embeddings. Stored in{' '}
            <code className="font-mono-tabular">DATA_DIR/models/</code> and verified with SHA-256.
          </p>
          {models.length > 0 && (
            <div className="flex items-center gap-3 mt-1 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
              <span className="inline-flex items-center gap-1">
                <HardDrive className="w-3 h-3 text-[var(--mm-accent)]" />
                {installedCount} / {models.length} installed
              </span>
              {installedBytes > 0 && <span>{formatModelSize(installedBytes)} on disk</span>}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={loading || verifying}
            onClick={() => void fetchModels()}
            aria-label="Refresh model catalog"
            className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            data-testid="models-verify-all-btn"
            disabled={verifying || loading}
            onClick={() => void handleVerifyAll()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-50 mm-radius"
          >
            <ShieldCheck className="w-3.5 h-3.5" />
            <span>{verifying ? 'Verifying…' : 'Verify All Integrity'}</span>
          </button>
        </div>
      </div>

      {/* Global Offline Mode Guard Banner */}
      {effectiveOfflineMode && (
        <div
          data-testid="models-offline-notice"
          role="status"
          className="flex items-start gap-2.5 p-3 border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)] mm-radius text-[11px]"
        >
          <WifiOff className="w-4 h-4 shrink-0 mt-0.5" />
          <div>
            <div className="font-semibold">Global Offline Mode is enabled</div>
            <p className="text-[var(--mm-fg)]/85 mt-0.5">
              Model downloads are blocked while Offline Mode is active. Turn off Offline Mode in
              Cloud Providers or Privacy &amp; Ops to download new weights. Already-installed models
              continue running 100% locally.
            </p>
          </div>
        </div>
      )}

      {/* Action Notice */}
      {actionNotice && (
        <div
          data-testid="models-action-notice"
          className={`px-3 py-2 text-[11px] border mm-radius ${
            actionNotice.tone === 'ok'
              ? 'border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
              : 'border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)]'
          }`}
        >
          {actionNotice.text}
        </div>
      )}

      {/* Verification Results Summary */}
      {verifyReport && (
        <div
          data-testid="models-verify-summary"
          className={`p-3 border mm-radius text-[11px] space-y-1 ${
            verifyReport.ok && verifyReport.corrupt_count === 0
              ? 'border-[var(--mm-success)]/45 bg-[var(--mm-success)]/10 text-[var(--mm-success)]'
              : 'border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)]'
          }`}
        >
          <div className="flex items-center gap-1.5 font-semibold">
            {verifyReport.ok && verifyReport.corrupt_count === 0 ? (
              <ShieldCheck className="w-4 h-4 shrink-0" />
            ) : (
              <AlertTriangle className="w-4 h-4 shrink-0" />
            )}
            <span>
              {verifyReport.corrupt_count > 0
                ? `Integrity check flagged ${verifyReport.corrupt_count} corrupt model${verifyReport.corrupt_count === 1 ? '' : 's'}`
                : verifyReport.checked_count === 0
                  ? 'No installed models to verify'
                  : `All ${verifyReport.valid_count} installed model${verifyReport.valid_count === 1 ? '' : 's'} passed SHA-256 verification`}
            </span>
          </div>
          <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
            Checked: {verifyReport.checked_count} · Verified: {verifyReport.valid_count} · Corrupt:{' '}
            {verifyReport.corrupt_count}
          </div>
        </div>
      )}

      {/* Model Catalog Grouped by Category */}
      {loading && models.length === 0 ? (
        <div className="py-6 text-center text-[11px] text-[var(--mm-fg-muted)] font-mono-tabular">
          Loading local AI model catalog…
        </div>
      ) : loadError && models.length === 0 ? (
        <div
          data-testid="models-load-error"
          className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius text-[11px] text-[var(--mm-fg-muted)]"
        >
          {loadError}
        </div>
      ) : groupedModels.length === 0 ? (
        <div className="p-4 border border-dashed border-[var(--mm-border)] mm-radius text-center text-[11px] text-[var(--mm-fg-muted)]">
          No local AI models available in catalog.
        </div>
      ) : (
        <div className="space-y-4">
          {groupedModels.map((group) => (
            <section
              key={group.meta.key}
              data-testid={`models-category-${group.meta.key}`}
              className="space-y-2"
            >
              <div className="flex items-center justify-between border-b border-[var(--mm-border)]/70 pb-1">
                <h5 className="text-xs font-semibold text-[var(--mm-fg)]">
                  {group.meta.label}
                </h5>
                <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                  {group.items.filter((m) => m.installed).length}/{group.items.length} installed
                </span>
              </div>

              <div className="space-y-2">
                {group.items.map((model) => {
                  const isBusy = busyModelId === model.id;
                  const displaySize = formatModelSize(
                    model.installed && model.installed_size_bytes
                      ? model.installed_size_bytes
                      : model.size_bytes,
                  );
                  const displayHash = shortHash(model.installed_sha256 ?? model.sha256);

                  return (
                    <div
                      key={model.id}
                      data-testid={`model-card-${model.id}`}
                      className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 mm-radius flex flex-col sm:flex-row sm:items-start justify-between gap-3"
                    >
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-[var(--mm-fg)]">
                            {model.name}
                          </span>
                          <span className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]">
                            {displaySize}
                          </span>
                          <span
                            data-testid={`model-license-${model.id}`}
                            className="font-mono-tabular text-[10px] px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)]"
                          >
                            {model.license_name}
                          </span>
                          <span
                            data-testid={`model-commercial-${model.id}`}
                            className={`text-[10px] px-1.5 py-0.5 rounded border font-medium ${
                              model.commercial_ok
                                ? 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 text-[var(--mm-success)]'
                                : 'border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                            }`}
                          >
                            {model.commercial_ok ? 'Commercial OK' : 'Non-Commercial'}
                          </span>
                          {renderVerificationBadge(model)}
                        </div>

                        <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                          {model.description}
                        </p>

                        <div className="flex flex-wrap items-center gap-2 font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                          <span>{model.filename}</span>
                          {displayHash && (
                            <span title={model.installed_sha256 ?? model.sha256 ?? undefined}>
                              SHA-256: {displayHash}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        {model.installed ? (
                          <button
                            type="button"
                            data-testid={`model-remove-${model.id}`}
                            disabled={busyModelId !== null || verifying}
                            onClick={() => void handleRemove(model)}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/12 disabled:opacity-45 mm-radius font-medium"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                            <span>
                              {isBusy && busyAction === 'remove' ? 'Removing…' : 'Remove'}
                            </span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            data-testid={`model-install-${model.id}`}
                            disabled={effectiveOfflineMode || busyModelId !== null || verifying}
                            title={
                              effectiveOfflineMode
                                ? 'Disabled while Global Offline Mode is enabled'
                                : `Download and verify ${model.name}`
                            }
                            onClick={() => void handleInstall(model)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 disabled:cursor-not-allowed mm-radius"
                          >
                            <Download className="w-3.5 h-3.5" />
                            <span>
                              {isBusy && busyAction === 'install' ? 'Installing…' : 'Install'}
                            </span>
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      {/* Local MCP Server Setup Snippet Card */}
      <div
        data-testid="mcp-setup-card"
        className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-2.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
            <Terminal className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>Local MCP Server (mirrormere mcp)</span>
          </div>
          <div className="flex items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer">
              <input
                type="checkbox"
                data-testid="mcp-allow-edits-toggle"
                checked={mcpAllowEdits}
                onChange={(e) => setMcpAllowEdits(e.target.checked)}
                className="accent-[var(--mm-accent)]"
              />
              <span>Include --allow-edits</span>
            </label>
            <button
              type="button"
              data-testid="mcp-copy-snippet-btn"
              onClick={() => void handleCopyMcpSnippet()}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
            >
              {mcpCopied ? (
                <>
                  <Check className="w-3 h-3 text-[var(--mm-success)]" />
                  <span>Copied!</span>
                </>
              ) : (
                <>
                  <Copy className="w-3 h-3" />
                  <span>Copy JSON</span>
                </>
              )}
            </button>
          </div>
        </div>

        <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
          Connect Claude Desktop, Cursor, or Antigravity directly to your local Mirrormere catalog
          over stdio JSON-RPC 2.0 (zero open TCP ports; read-only by default — never modifies
          original photos on disk).
        </p>

        <pre
          data-testid="mcp-snippet-code"
          className="p-2.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius font-mono-tabular text-[11px] text-[var(--mm-fg)] overflow-x-auto select-all"
        >
          {mcpSnippet}
        </pre>
      </div>
    </div>
  );
});
