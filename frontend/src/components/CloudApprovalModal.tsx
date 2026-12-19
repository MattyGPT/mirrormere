import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Cloud,
  DollarSign,
  KeyRound,
  ShieldCheck,
  Sparkles,
  WifiOff,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  CloudApprovalOut,
  CloudEstimateResponse,
  CloudOperationType,
  CloudOutputResolution,
} from '../api/types';
import { formatCloudModelName, formatCloudStatus } from '../utils/labels';

export interface CloudApprovalLaunch {
  operationType: CloudOperationType;
  assets: AssetSummary[];
  burstGroupId?: number;
  bookId?: number;
  pseudonymizePeople?: boolean;
  instruction?: string;
  proposalId?: number;
}

interface CloudApprovalModalProps {
  launch: CloudApprovalLaunch | null;
  onClose: () => void;
  onApproved?: (approval: CloudApprovalOut) => void;
}

const REASONING_MODELS = ['gemini-4-neon', 'gemini-4-carbon', 'gemini-3.8-flash'];
const IMAGE_MODELS = ['gemini-nano-banana-3', 'gemini-3-pro-image'];

function operationTitle(op: CloudOperationType): string {
  switch (op) {
    case 'cloud_burst_score':
      return 'Pick Best Burst Shot (Gemini)';
    case 'cloud_edit_propose':
      return 'Suggest Photo Edits (Gemini)';
    case 'cloud_cleanup_nano':
      return 'Remove Distraction (Nano Banana 3)';
    case 'cloud_book_curate':
      return 'Curate Photo Book (Gemini)';
  }
}

export function CloudApprovalModal({ launch, onClose, onApproved }: CloudApprovalModalProps) {
  const isImageOp = launch?.operationType === 'cloud_cleanup_nano';
  const isBookOp = launch?.operationType === 'cloud_book_curate';
  const [modelId, setModelId] = useState<string>(
    isImageOp ? 'gemini-nano-banana-3' : 'gemini-4-neon',
  );
  const [resolution, setResolution] = useState<CloudOutputResolution>('2K');
  const [pseudonymizePeople, setPseudonymizePeople] = useState<boolean>(
    launch?.pseudonymizePeople ?? true,
  );
  const [estimate, setEstimate] = useState<CloudEstimateResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [approval, setApproval] = useState<CloudApprovalOut | null>(null);

  useEffect(() => {
    if (!launch) return;
    setModelId(launch.operationType === 'cloud_cleanup_nano' ? 'gemini-nano-banana-3' : 'gemini-4-neon');
    setResolution('2K');
    setPseudonymizePeople(launch.pseudonymizePeople ?? true);
    setApproval(null);
    setError(null);
  }, [launch]);

  useEffect(() => {
    if (!launch) return;
    let cancelled = false;
    setLoading(true);
    setError(null);

    apiClient
      .estimateCloud({
        operation_type: launch.operationType,
        asset_ids: launch.assets.map((a) => a.id),
        burst_group_id: launch.burstGroupId,
        book_id: launch.bookId,
        pseudonymize_people: isBookOp ? pseudonymizePeople : undefined,
        model_id: modelId,
        instruction: launch.instruction,
        proposal_id: launch.proposalId,
        output_resolution: isImageOp ? resolution : undefined,
      })
      .then((res) => {
        if (!cancelled) setEstimate(res);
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

    return () => {
      cancelled = true;
    };
  }, [launch, modelId, resolution, isImageOp, isBookOp, pseudonymizePeople]);

  if (!launch) return null;

  const blockedReason = estimate
    ? estimate.offline_mode
      ? 'Offline Mode is ON. Turn off Offline Mode in Settings → Cloud AI & Privacy to approve cloud requests.'
      : !estimate.api_key_configured
        ? 'No Gemini API key saved. Add your API key in Settings → Cloud AI & Privacy first.'
        : estimate.would_exceed_budget
          ? `Estimated cost ($${estimate.estimated_cost_usd.toFixed(4)}) would exceed your remaining monthly spend cap ($${estimate.remaining_budget_usd.toFixed(2)}).`
          : null
    : null;

  const canConfirm = Boolean(estimate && !blockedReason && !loading && !submitting && !approval);

  const handleConfirm = async () => {
    if (!estimate || blockedReason) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiClient.approveCloud({
        operation_type: launch.operationType,
        asset_ids: launch.assets.map((a) => a.id),
        burst_group_id: launch.burstGroupId,
        book_id: launch.bookId,
        pseudonymize_people: isBookOp ? pseudonymizePeople : undefined,
        model_id: modelId,
        proxy_tier: estimate.proxy_tier,
        instruction: launch.instruction,
        proposal_id: launch.proposalId,
        output_resolution: isImageOp ? resolution : undefined,
        user_confirmed: true,
        max_budget_usd: Math.max(0.05, Number((estimate.estimated_cost_usd * 1.5).toFixed(4))),
      });
      setApproval(res);
      onApproved?.(res);
    } catch (err) {
      setError(`Approval failed: ${String(err)}`);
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

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Cloud AI Approval Gate"
      data-testid="cloud-approval-modal"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cloud className="w-4 h-4 text-[var(--mm-accent)]" />
            <h2 className="text-sm font-semibold">{operationTitle(launch.operationType)}</h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close cloud approval modal"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-4 space-y-4">
          {/* Privacy Guarantee Badge */}
          <div
            data-testid="cloud-privacy-badge"
            className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius"
          >
            <ShieldCheck className="w-4 h-4 shrink-0" />
            <span className="font-medium">
              Resized preview only · GPS &amp; camera info stripped · original never leaves your
              computer
            </span>
          </div>

          {/* Model & Resolution Selectors */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Model</span>
              <select
                aria-label="Cloud model"
                value={modelId}
                onChange={(e) => setModelId(e.target.value)}
                disabled={Boolean(approval)}
                className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                {(isImageOp ? IMAGE_MODELS : REASONING_MODELS).map((m) => (
                  <option key={m} value={m}>
                    {formatCloudModelName(m)}
                  </option>
                ))}
              </select>
            </label>

            {isImageOp && (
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
            )}
          </div>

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

          {launch.instruction && (
            <div className="p-2.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block mb-0.5">
                Instruction
              </span>
              <p className="text-xs text-[var(--mm-fg)]">{launch.instruction}</p>
            </div>
          )}

          {/* Asset Preview Strip */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between text-[11px] text-[var(--mm-fg-muted)]">
              <span>
                Photos included ({launch.assets.length})
              </span>
              {estimate && (
                <span className="font-mono-tabular">
                  Resized preview (max {estimate.max_proxy_long_edge}px ·{' '}
                  {estimate.estimated_payload_mb.toFixed(2)} MB)
                </span>
              )}
            </div>
            <div className="flex items-center gap-1.5 overflow-x-auto py-0.5">
              {launch.assets.slice(0, 8).map((a) => (
                <div
                  key={a.id}
                  className="w-12 h-12 shrink-0 overflow-hidden mm-radius border border-[var(--mm-border)] bg-[var(--mm-bg)]"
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
                </div>
              ))}
            </div>
          </div>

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
                <div className="flex items-center justify-between text-[10px] text-[var(--mm-fg-muted)]">
                  <span>{estimate.pricing_note}</span>
                  <span className="font-mono-tabular">
                    Remaining: ${estimate.remaining_budget_usd.toFixed(2)}
                  </span>
                </div>
              </div>
            </div>
          ) : null}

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
                Approved (#{approval.approval_id}) — {formatCloudStatus(approval.status)}. Expires
                automatically in 30 minutes if unused.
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
                <span>{submitting ? 'Approving…' : 'Approve & Send to Cloud'}</span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
