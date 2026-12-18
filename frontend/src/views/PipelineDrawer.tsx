import { useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Cpu,
  Pause,
  Play,
  RefreshCw,
  Server,
  WifiOff,
  X,
} from 'lucide-react';
import type { LaneName, PipelineLaneStatus, PipelineStatusResponse } from '../api/types';

interface PipelineDrawerProps {
  open: boolean;
  status: PipelineStatusResponse | null;
  onClose: () => void;
  onRefresh: () => Promise<void> | void;
  onPauseLane: (lane: string) => Promise<void> | void;
  onResumeLane: (lane: string) => Promise<void> | void;
  onPauseAll: () => Promise<void> | void;
  onResumeAll: () => Promise<void> | void;
}

const CANONICAL_LANES: Array<{ lane: LaneName; label: string; desc: string }> = [
  { lane: 'ui_urgent', label: 'UI Urgent', desc: 'On-demand loupe previews & interactive jobs' },
  { lane: 'ingest_fast', label: 'Ingest Fast', desc: 'File discovery, hashing & EXIF/GeoNames' },
  { lane: 'thumbs', label: 'Thumbnails', desc: 'pyvips micro/grid proxies & video posters' },
  { lane: 'face_cpu', label: 'Faces (CPU)', desc: 'InsightFace ONNX CPU (0 MiB VRAM)' },
  { lane: 'vlm_local', label: 'Local VLM', desc: 'llama-server structured tagging (1 slot)' },
  { lane: 'cloud_optin', label: 'Cloud Opt-In', desc: 'Explicitly approved Gemini & Nano Banana 3' },
];

function isLanePaused(state: string): boolean {
  return state !== 'running';
}

function pausedBadgeLabel(state: string): string {
  if (state === 'paused_offline') return 'PAUSED (OFFLINE)';
  if (state === 'paused_circuit_breaker') return 'PAUSED (CIRCUIT)';
  return 'PAUSED';
}

function circuitBadge(circuitState: string): { label: string; cls: string } {
  const s = circuitState.toLowerCase();
  if (s === 'open') {
    return {
      label: 'OPEN',
      cls: 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]',
    };
  }
  if (s === 'half_open') {
    return {
      label: 'HALF-OPEN',
      cls: 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]',
    };
  }
  return {
    label: 'CLOSED',
    cls: 'border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 text-[var(--mm-success)]',
  };
}

export function PipelineDrawer({
  open,
  status,
  onClose,
  onRefresh,
  onPauseLane,
  onResumeLane,
  onPauseAll,
  onResumeAll,
}: PipelineDrawerProps) {
  const [busyKey, setBusyKey] = useState<string | null>(null);

  if (!open) return null;

  const laneMap = new Map<string, PipelineLaneStatus>();
  for (const l of status?.lanes ?? []) {
    laneMap.set(l.lane, l);
  }

  const runAction = async (key: string, fn: () => Promise<void> | void) => {
    setBusyKey(key);
    try {
      await fn();
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/50 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="Pipeline Status"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md h-full bg-[var(--mm-bg-elevated)] border-l border-[var(--mm-border)] shadow-2xl flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Activity className="w-4 h-4 text-[var(--mm-accent)]" />
            <h2 className="text-sm font-semibold text-[var(--mm-fg)]">Background Pipeline</h2>
            {status?.offline_mode && (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] rounded">
                <WifiOff className="w-2.5 h-2.5" />
                Offline
              </span>
            )}
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => void runAction('refresh', onRefresh)}
              title="Refresh pipeline status"
              aria-label="Refresh pipeline status"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busyKey === 'refresh' ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close pipeline drawer"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {/* Global Controls */}
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busyKey !== null}
              onClick={() => void runAction('pause-all', onPauseAll)}
              className="flex-1 flex items-center justify-center gap-1.5 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
            >
              <Pause className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
              <span>Pause All</span>
            </button>
            <button
              type="button"
              disabled={busyKey !== null}
              onClick={() => void runAction('resume-all', onResumeAll)}
              className="flex-1 flex items-center justify-center gap-1.5 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-success)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
            >
              <Play className="w-3.5 h-3.5 text-[var(--mm-success)]" />
              <span>Resume All</span>
            </button>
          </div>

          {/* Global Counts Summary */}
          {status && (
            <div className="grid grid-cols-5 gap-1.5 font-mono-tabular text-center">
              {[
                { label: 'QUEUED', val: status.counts.queued, color: 'var(--mm-fg)' },
                { label: 'RUN', val: status.counts.running, color: 'var(--mm-accent)' },
                { label: 'DONE', val: status.counts.succeeded, color: 'var(--mm-success)' },
                { label: 'FAIL', val: status.counts.failed, color: 'var(--mm-warning)' },
                { label: 'DEAD', val: status.counts.dead_letter, color: 'var(--mm-danger)' },
              ].map((stat) => (
                <div
                  key={stat.label}
                  className="bg-[var(--mm-bg)] border border-[var(--mm-border)]/70 py-1.5 px-1 mm-radius"
                >
                  <div className="text-[9px] text-[var(--mm-fg-muted)]">{stat.label}</div>
                  <div className="text-xs font-semibold" style={{ color: stat.color }}>
                    {stat.val.toLocaleString()}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* llama-server Connection Card */}
          <div className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/80 p-3 mm-radius space-y-1.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <Server className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>llama-server</span>
              </div>
              {status?.llama_status ? (
                <span
                  className={`px-1.5 py-0.5 text-[10px] font-mono-tabular font-semibold rounded border ${
                    status.llama_status.reachable
                      ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                      : 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
                  }`}
                >
                  {status.llama_status.reachable ? 'ONLINE' : 'OFFLINE'}
                </span>
              ) : (
                <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                  UNKNOWN
                </span>
              )}
            </div>

            {status?.llama_status && (
              <div className="space-y-1 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                <div className="truncate">{status.llama_status.base_url}</div>
                <div className="flex items-center gap-1.5">
                  <Cpu className="w-3 h-3 text-[var(--mm-fg-muted)] shrink-0" />
                  <span className="text-[var(--mm-fg)] truncate">
                    {status.llama_status.active_model ?? 'No active model loaded'}
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* 6 Lanes List */}
          <div className="space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Worker Lanes (6)
            </div>

            {CANONICAL_LANES.map((meta) => {
              const data = laneMap.get(meta.lane) ?? {
                lane: meta.lane,
                state: 'running',
                concurrency_limit: 1,
                circuit_state: 'closed',
                queued: 0,
                running: 0,
                failed: 0,
              };
              const paused = isLanePaused(data.state);
              const circuit = circuitBadge(data.circuit_state);

              return (
                <div
                  key={meta.lane}
                  data-testid={`pipeline-lane-${meta.lane}`}
                  className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/65 p-3 mm-radius space-y-2"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="text-xs font-semibold text-[var(--mm-fg)]">
                          {meta.label}
                        </span>
                        <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                          {meta.lane}
                        </span>
                      </div>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">{meta.desc}</p>
                    </div>

                    <button
                      type="button"
                      disabled={busyKey !== null}
                      onClick={() =>
                        void runAction(
                          meta.lane,
                          paused ? () => onResumeLane(meta.lane) : () => onPauseLane(meta.lane),
                        )
                      }
                      className={`shrink-0 inline-flex items-center gap-1 px-2 py-1 text-[11px] border mm-radius transition-colors disabled:opacity-50 ${
                        paused
                          ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-warning)]'
                      }`}
                    >
                      {paused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
                      <span>{paused ? 'Resume' : 'Pause'}</span>
                    </button>
                  </div>

                  <div className="flex items-center justify-between gap-2 pt-1 border-t border-[var(--mm-border)]/60 font-mono-tabular text-[11px]">
                    <div className="flex items-center gap-3 text-[var(--mm-fg-muted)]">
                      <span>
                        Q: <strong className="text-[var(--mm-fg)]">{data.queued}</strong>
                      </span>
                      <span>
                        R: <strong className="text-[var(--mm-accent)]">{data.running}</strong>/
                        {data.concurrency_limit}
                      </span>
                      <span>
                        F:{' '}
                        <strong
                          className={
                            data.failed > 0 ? 'text-[var(--mm-danger)]' : 'text-[var(--mm-fg)]'
                          }
                        >
                          {data.failed}
                        </strong>
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5">
                      {paused && (
                        <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
                          {pausedBadgeLabel(data.state)}
                        </span>
                      )}
                      <span
                        className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] rounded border ${circuit.cls}`}
                      >
                        {data.circuit_state === 'open' && <AlertTriangle className="w-2.5 h-2.5" />}
                        {circuit.label}
                      </span>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
