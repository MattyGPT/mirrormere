import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BatteryCharging,
  BatteryWarning,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  HardDrive,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Server,
  Sparkles,
  Thermometer,
  Trash2,
  WifiOff,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  DeadLetterJobOut,
  LaneName,
  PipelineLaneStatus,
  PipelineStatusResponse,
  ThermalStatusOut,
} from '../api/types';
import { FlashNumber } from '../components/FlashNumber';
import { formatErrorCode, formatJobType, formatLaneLabel } from '../utils/labels';

interface PipelineDrawerProps {
  open: boolean;
  status: PipelineStatusResponse | null;
  onClose: () => void;
  onRefresh: () => Promise<void> | void;
  onPauseLane: (lane: string) => Promise<void> | void;
  onResumeLane: (lane: string) => Promise<void> | void;
  onPauseAll: () => Promise<void> | void;
  onResumeAll: () => Promise<void> | void;
  onAccelerateCloudTagging?: () => void;
  onOpenCloudAccelerate?: () => void;
  onClearExpiredCloudJobs?: () => Promise<void> | void;
  onOpenAssetById?: (assetId: number) => void;
  onOpenThermalSettings?: () => void;
}

const CANONICAL_LANES: Array<{ lane: LaneName; label: string; desc: string }> = [
  {
    lane: 'ui_urgent',
    label: 'Quick Previews',
    desc: 'Instant previews and interactive actions while you browse',
  },
  {
    lane: 'ingest_fast',
    label: 'Photo Import & Info',
    desc: 'Finds new photos, reads camera details, and looks up places',
  },
  {
    lane: 'thumbs',
    label: 'Thumbnails',
    desc: 'Builds fast grid previews and video cover frames',
  },
  {
    lane: 'face_cpu',
    label: 'Face Detection',
    desc: 'Finds and groups faces privately on your processor (no GPU memory used)',
  },
  {
    lane: 'visual_embed_cpu',
    label: 'Visual Search Index',
    desc: 'Enables instant visual search & similar photos',
  },
  {
    lane: 'ocr_cpu',
    label: 'Text Recognition (OCR)',
    desc: 'Reads text inside signs, menus & screenshots',
  },
  {
    lane: 'audio_cpu',
    label: 'Video Speech Transcription',
    desc: 'Transcribes spoken dialogue in your videos privately on your processor',
  },
  {
    lane: 'vlm_local',
    label: 'Local AI Tagging',
    desc: 'Describes scenes and adds searchable tags using your local AI model',
  },
  {
    lane: 'cloud_optin',
    label: 'Cloud AI (Opt-In)',
    desc: 'Runs only the Cloud AI tasks you explicitly approve',
  },
];

function isLanePaused(state: string): boolean {
  return state !== 'running';
}

function pausedBadgeLabel(state: string, lane: string, isThermalPaused = false): string {
  if (isThermalPaused) return 'Cooling Down';
  if (state === 'paused_offline') return 'Paused (Offline)';
  if (state === 'paused_circuit_breaker') {
    return lane === 'vlm_local' ? 'Waiting for Local AI' : 'Paused (Auto-Retry)';
  }
  return 'Paused';
}

function formatThermalBannerText(thermal: ThermalStatusOut): string {
  const parts: string[] = [];
  if (
    thermal.nvme_temp_c !== null &&
    (thermal.nvme_temp_c >= thermal.max_nvme_c || thermal.nvme_temp_c > thermal.resume_nvme_c)
  ) {
    parts.push(`SSD ${Math.round(thermal.nvme_temp_c)}°C → resumes at ${thermal.resume_nvme_c}°C`);
  }
  if (
    thermal.max_compute_temp_c !== null &&
    (thermal.max_compute_temp_c >= thermal.max_cpu_gpu_c ||
      thermal.max_compute_temp_c > thermal.resume_cpu_gpu_c)
  ) {
    parts.push(
      `CPU/GPU ${Math.round(thermal.max_compute_temp_c)}°C → resumes at ${thermal.resume_cpu_gpu_c}°C`,
    );
  }
  if (parts.length > 0) {
    return `Thermal Guard: Cooling down (${parts.join(' · ')})`;
  }
  if (thermal.reason) {
    return `Thermal Guard: ${thermal.reason}`;
  }
  return 'Thermal Guard: Cooling down — heavy queues paused automatically';
}

function thermalToneClass(state: ThermalStatusOut['state']): string {
  if (state === 'throttled') return 'text-rose-400';
  if (state === 'warm') return 'text-amber-400';
  return 'text-emerald-400';
}

function circuitBadge(
  circuitState: string,
  lane: string,
  running: number,
  paused: boolean,
  expiredQueued = 0,
): { label: string; cls: string; working?: boolean; warning?: boolean } {
  const s = circuitState.toLowerCase();
  if (s === 'open') {
    return {
      label: lane === 'vlm_local' ? 'Waiting for Local AI' : 'Auto-Paused',
      cls: 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]',
    };
  }
  if (s === 'half_open') {
    return {
      label: 'Checking…',
      cls: 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]',
    };
  }
  if (!paused && running > 0) {
    return {
      label: 'Working',
      cls: 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]',
      working: true,
    };
  }
  if (!paused && lane === 'cloud_optin' && expiredQueued > 0) {
    return {
      label: 'Approval Expired',
      cls: 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]',
      warning: true,
    };
  }
  return {
    label: 'Ready',
    cls: 'border-[var(--mm-success)]/35 bg-[var(--mm-success)]/10 text-[var(--mm-success)]',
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
  onAccelerateCloudTagging,
  onOpenCloudAccelerate,
  onClearExpiredCloudJobs,
  onOpenAssetById,
  onOpenThermalSettings,
}: PipelineDrawerProps) {
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [thermalActionError, setThermalActionError] = useState<string | null>(null);
  const [deadLetterOpen, setDeadLetterOpen] = useState(false);
  const [deadLetterJobs, setDeadLetterJobs] = useState<DeadLetterJobOut[]>([]);
  const [loadingDeadLetter, setLoadingDeadLetter] = useState(false);
  const [expandedErrorIds, setExpandedErrorIds] = useState<Record<number, boolean>>({});
  const doneSamplesRef = useRef<Array<{ ts: number; done: number }>>([]);
  const [throughputPerMin, setThroughputPerMin] = useState<number | null>(null);

  const deadLetterCount = status?.counts.dead_letter ?? 0;
  const succeededCount = status?.counts.succeeded;

  useEffect(() => {
    if (!open || succeededCount === undefined) {
      doneSamplesRef.current = [];
      setThroughputPerMin(null);
      return;
    }

    const now = Date.now();
    const samples = doneSamplesRef.current;
    const last = samples[samples.length - 1];

    if (last && succeededCount < last.done) {
      doneSamplesRef.current = [{ ts: now, done: succeededCount }];
      setThroughputPerMin(null);
      return;
    }

    if (!last || last.done !== succeededCount) {
      samples.push({ ts: now, done: succeededCount });
    }

    const cutoff = now - 60_000;
    while (samples.length > 2) {
      const oldest = samples[0];
      if (!oldest || oldest.ts >= cutoff) break;
      samples.shift();
    }

    const first = samples[0];
    const newest = samples[samples.length - 1];
    if (samples.length >= 2 && first && newest) {
      const deltaDone = newest.done - first.done;
      const deltaMs = newest.ts - first.ts;
      if (deltaDone > 0 && deltaMs >= 500) {
        const rate = Math.round((deltaDone / deltaMs) * 60_000);
        setThroughputPerMin(rate > 0 ? rate : null);
      }
    }
  }, [open, succeededCount]);

  useEffect(() => {
    if (!open) return;
    if (deadLetterCount > 0) {
      setDeadLetterOpen(true);
    } else if (!deadLetterOpen) {
      setDeadLetterJobs([]);
    }
  }, [open, deadLetterCount, deadLetterOpen]);

  useEffect(() => {
    if (!open || !deadLetterOpen) return;
    let cancelled = false;
    setLoadingDeadLetter(true);
    apiClient
      .getDeadLetterJobs(50)
      .then((res) => {
        if (!cancelled) setDeadLetterJobs(res.items ?? []);
      })
      .catch(() => {
        if (!cancelled) setDeadLetterJobs([]);
      })
      .finally(() => {
        if (!cancelled) setLoadingDeadLetter(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, deadLetterOpen, deadLetterCount]);

  if (!open) return null;

  const laneMap = new Map<string, PipelineLaneStatus>();
  for (const l of status?.lanes ?? []) {
    laneMap.set(l.lane, l);
  }
  const canonicalSet = new Set<string>(CANONICAL_LANES.map((m) => m.lane));
  const displayLanes: Array<{ lane: string; label: string; desc: string }> = [
    ...CANONICAL_LANES,
    ...(status?.lanes ?? [])
      .filter((l) => !canonicalSet.has(l.lane))
      .map((l) => ({
        lane: l.lane,
        label: formatLaneLabel(l.lane),
        desc: 'Background processing queue',
      })),
  ];

  const evaluatedLanes =
    status && status.lanes.length > 0
      ? status.lanes
      : displayLanes.map((meta) => ({
          lane: meta.lane,
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        }));
  const pausedCount = evaluatedLanes.filter((l) => isLanePaused(l.state)).length;
  const totalLanes = evaluatedLanes.length;
  const allPaused = totalLanes > 0 && pausedCount === totalLanes;
  const somePaused = pausedCount > 0 && pausedCount < totalLanes;
  const allRunning = pausedCount === 0;

  const queuedTotal = status?.counts.queued ?? 0;
  const runningTotal = status?.counts.running ?? 0;
  const doneTotal = status?.counts.succeeded ?? 0;
  const totalWork = doneTotal + queuedTotal + runningTotal;
  const hasActiveWork = runningTotal > 0 || queuedTotal > 0;
  const progressPct =
    totalWork > 0 ? Math.min(100, Math.max(0, (doneTotal / totalWork) * 100)) : 0;

  const thermalStatus = status?.thermal_status ?? null;
  const thermalPausedSet = new Set<string>(
    thermalStatus?.state === 'throttled' ? (thermalStatus.paused_lanes ?? []) : [],
  );
  const thermalReadoutParts: string[] = [];
  if (thermalStatus?.max_compute_temp_c !== null && thermalStatus?.max_compute_temp_c !== undefined) {
    thermalReadoutParts.push(`CPU/GPU ${Math.round(thermalStatus.max_compute_temp_c)}°C`);
  }
  if (thermalStatus?.nvme_temp_c !== null && thermalStatus?.nvme_temp_c !== undefined) {
    thermalReadoutParts.push(`SSD ${Math.round(thermalStatus.nvme_temp_c)}°C`);
  }
  const thermalTooltipParts: string[] = [];
  if (thermalStatus?.cpu_temp_c !== null && thermalStatus?.cpu_temp_c !== undefined) {
    thermalTooltipParts.push(`CPU ${thermalStatus.cpu_temp_c.toFixed(1)}°C`);
  }
  if (thermalStatus?.gpu_temp_c !== null && thermalStatus?.gpu_temp_c !== undefined) {
    thermalTooltipParts.push(`GPU ${thermalStatus.gpu_temp_c.toFixed(1)}°C`);
  }
  if (thermalStatus?.nvme_temp_c !== null && thermalStatus?.nvme_temp_c !== undefined) {
    thermalTooltipParts.push(`NVMe SSD ${thermalStatus.nvme_temp_c.toFixed(1)}°C`);
  }
  const hasThermalCardInfo =
    thermalStatus !== null &&
    (thermalReadoutParts.length > 0 ||
      thermalStatus.state === 'warm' ||
      thermalStatus.state === 'throttled');

  const runAction = async (key: string, fn: () => Promise<void> | void) => {
    setBusyKey(key);
    try {
      await fn();
    } finally {
      setBusyKey(null);
    }
  };

  const nextCpuGpuLimit = thermalStatus ? Math.min(95, thermalStatus.max_cpu_gpu_c + 5) : 95;
  const canRaiseCpuGpuLimit = thermalStatus !== null && thermalStatus.max_cpu_gpu_c < 95;

  const handleDisableThermalGuard = async () => {
    setThermalActionError(null);
    setBusyKey('thermal-disable');
    try {
      await apiClient.patchSettings({ thermal_guard_enabled: 'false' });
      await onRefresh();
    } catch (err) {
      setThermalActionError(`Could not disable Thermal Guard: ${String(err)}`);
    } finally {
      setBusyKey(null);
    }
  };

  const handleRaiseThermalLimit = async () => {
    if (!canRaiseCpuGpuLimit) return;
    setThermalActionError(null);
    setBusyKey('thermal-raise');
    try {
      await apiClient.patchSettings({ thermal_max_cpu_gpu_c: String(nextCpuGpuLimit) });
      await onRefresh();
    } catch (err) {
      setThermalActionError(`Could not raise limit: ${String(err)}`);
    } finally {
      setBusyKey(null);
    }
  };

  const handleClearExpiredCloud = async () => {
    await runAction('clear-expired-cloud', async () => {
      if (onClearExpiredCloudJobs) {
        await onClearExpiredCloudJobs();
      } else {
        const res = await apiClient.getDeadLetterJobs(200);
        const cloudJobs = (res.items ?? []).filter((j) => j.lane === 'cloud_optin');
        if (cloudJobs.length > 0) {
          await Promise.all(cloudJobs.map((j) => apiClient.cancelJob(j.id)));
          setDeadLetterJobs((prev) => prev.filter((j) => j.lane !== 'cloud_optin'));
        } else {
          await apiClient.dismissAllDeadLetterJobs();
        }
      }
      await onRefresh();
    });
  };

  const handleReapproveCloud = onOpenCloudAccelerate ?? onAccelerateCloudTagging;

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/50 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="Background Tasks"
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
            <h2 className="text-sm font-semibold text-[var(--mm-fg)]">Background Tasks</h2>
            <span
              data-testid="pipeline-live-indicator"
              title="Updating live via server events"
              className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 text-[var(--mm-success)]"
            >
              <span className="relative flex h-1.5 w-1.5">
                <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[var(--mm-success)] opacity-75 motion-reduce:hidden" />
                <span className="relative inline-flex rounded-full h-1.5 w-1.5 bg-[var(--mm-success)]" />
              </span>
              <span>Live</span>
            </span>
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
              title="Refresh background task status"
              aria-label="Refresh background task status"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busyKey === 'refresh' ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close background tasks drawer"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {/* Stateful Global Control & Progress Banner */}
          {allRunning && hasActiveWork && (
            <div
              data-testid="pipeline-state-banner"
              className="border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 p-3 mm-radius space-y-2.5"
            >
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="inline-flex items-center gap-2 font-semibold text-[var(--mm-success)]">
                  <span className="relative flex h-2 w-2 shrink-0" aria-hidden="true">
                    <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[var(--mm-success)] opacity-75 motion-reduce:hidden" />
                    <span className="relative inline-flex rounded-full h-2 w-2 bg-[var(--mm-success)]" />
                  </span>
                  <span>Working · {runningTotal.toLocaleString()} active</span>
                </span>
                <span className="inline-flex items-center gap-2 font-mono-tabular tabular-nums text-[11px] text-[var(--mm-fg-muted)]">
                  {throughputPerMin !== null && (
                    <span data-testid="pipeline-throughput" className="text-[var(--mm-success)]">
                      ~{throughputPerMin.toLocaleString()}/min
                    </span>
                  )}
                  {totalWork > 0 && <span>{progressPct.toFixed(1)}%</span>}
                </span>
              </div>

              {totalWork > 0 && (
                <div
                  role="progressbar"
                  aria-label="Background tasks completion"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(progressPct)}
                  className="h-1.5 w-full rounded-full bg-[var(--mm-bg)]/80 overflow-hidden"
                >
                  <div
                    className="h-full rounded-full bg-[var(--mm-success)] transition-[width] duration-500 ease-out"
                    style={{ width: `${progressPct}%` }}
                  />
                </div>
              )}

              <button
                type="button"
                disabled={busyKey !== null}
                onClick={() => void runAction('pause-all', onPauseAll)}
                className="w-full flex items-center justify-center gap-1.5 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
              >
                <Pause className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                <span>Pause All</span>
              </button>
            </div>
          )}

          {allRunning && !hasActiveWork && (
            <div
              data-testid="pipeline-state-banner"
              className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/80 px-3 py-2.5 mm-radius flex items-center justify-between gap-2"
            >
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--mm-fg)]">
                <CheckCircle2 className="w-3.5 h-3.5 text-[var(--mm-success)] shrink-0" />
                <span>All caught up · Idle</span>
              </span>
              <button
                type="button"
                disabled={busyKey !== null}
                onClick={() => void runAction('pause-all', onPauseAll)}
                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
              >
                <Pause className="w-3 h-3 text-[var(--mm-warning)]" />
                <span>Pause All</span>
              </button>
            </div>
          )}

          {somePaused && (
            <div
              data-testid="pipeline-state-banner"
              className="border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/10 p-3 mm-radius space-y-2.5"
            >
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="inline-flex items-center gap-1.5 font-medium text-[var(--mm-fg)]">
                  {runningTotal > 0 ? (
                    <>
                      <span className="relative flex h-2 w-2 shrink-0" aria-hidden="true">
                        <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[var(--mm-success)] opacity-75 motion-reduce:hidden" />
                        <span className="relative inline-flex rounded-full h-2 w-2 bg-[var(--mm-success)]" />
                      </span>
                      <span>
                        Working · {runningTotal.toLocaleString()} active · {pausedCount} paused
                      </span>
                    </>
                  ) : (
                    <span>
                      {pausedCount} of {totalLanes} paused
                    </span>
                  )}
                </span>
                {throughputPerMin !== null && hasActiveWork && (
                  <span
                    data-testid="pipeline-throughput"
                    className="font-mono-tabular tabular-nums text-[11px] text-[var(--mm-success)]"
                  >
                    ~{throughputPerMin.toLocaleString()}/min
                  </span>
                )}
              </div>

              {hasActiveWork && totalWork > 0 && (
                <div
                  role="progressbar"
                  aria-label="Background tasks completion"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(progressPct)}
                  className="h-1.5 w-full rounded-full bg-[var(--mm-bg)]/80 overflow-hidden"
                >
                  <div
                    className="h-full rounded-full bg-[var(--mm-success)] transition-[width] duration-500 ease-out"
                    style={{ width: `${progressPct}%` }}
                  />
                </div>
              )}

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={busyKey !== null}
                  onClick={() => void runAction('pause-all', onPauseAll)}
                  className="flex-1 flex items-center justify-center gap-1.5 py-1.5 text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-warning)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors disabled:opacity-50"
                >
                  <Pause className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                  <span>Pause All</span>
                </button>
                <button
                  type="button"
                  disabled={busyKey !== null}
                  onClick={() => void runAction('resume-all', onResumeAll)}
                  className="flex-1 flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 hover:bg-[var(--mm-accent)]/25 text-[var(--mm-accent)] mm-radius transition-colors disabled:opacity-50"
                >
                  <Play className="w-3.5 h-3.5" />
                  <span>Resume {pausedCount} Paused</span>
                </button>
              </div>
            </div>
          )}

          {allPaused && (
            <div
              data-testid="pipeline-state-banner"
              className="border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/10 p-3 mm-radius space-y-2.5"
            >
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--mm-accent)]">
                  <Pause className="w-3.5 h-3.5 shrink-0" />
                  <span>Paused</span>
                </span>
                {queuedTotal > 0 && (
                  <span className="font-mono-tabular tabular-nums text-[11px] text-[var(--mm-fg-muted)]">
                    {queuedTotal.toLocaleString()} waiting
                  </span>
                )}
              </div>

              <button
                type="button"
                disabled={busyKey !== null}
                onClick={() => void runAction('resume-all', onResumeAll)}
                className="w-full flex items-center justify-center gap-1.5 py-1.5 text-xs font-semibold border border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[var(--mm-bg)] hover:opacity-90 mm-radius transition-opacity disabled:opacity-50"
              >
                <Play className="w-3.5 h-3.5" />
                <span>Resume All</span>
              </button>
            </div>
          )}

          {/* Global Counts Summary */}
          {status && (
            <div className="grid grid-cols-5 gap-1.5 font-mono-tabular tabular-nums text-center">
              {[
                {
                  label: 'QUEUED',
                  val: status.counts.queued,
                  color: 'var(--mm-fg)',
                  title: 'Tasks waiting to run',
                  flashTone: 'accent' as const,
                  onlyOnIncrease: false,
                  testId: 'pipeline-count-queued',
                },
                {
                  label: 'ACTIVE',
                  val: status.counts.running,
                  color: 'var(--mm-accent)',
                  title: 'Tasks running right now',
                  flashTone: 'accent' as const,
                  onlyOnIncrease: false,
                  testId: 'pipeline-count-active',
                },
                {
                  label: 'DONE',
                  val: status.counts.succeeded,
                  color: 'var(--mm-success)',
                  title: 'Completed tasks',
                  flashTone: 'success' as const,
                  onlyOnIncrease: true,
                  testId: 'pipeline-count-done',
                },
                {
                  label: 'RETRYING',
                  val: status.counts.failed,
                  color: 'var(--mm-warning)',
                  title: 'Temporary failures waiting to retry',
                  flashTone: null,
                  onlyOnIncrease: false,
                  testId: undefined,
                },
                {
                  label: 'FAILED',
                  val: status.counts.dead_letter,
                  color: 'var(--mm-danger)',
                  title:
                    "Tasks that failed multiple times and were set aside so they don't block the queue. You can retry or dismiss them anytime.",
                  flashTone: null,
                  onlyOnIncrease: false,
                  testId: undefined,
                },
              ].map((stat) => (
                <div
                  key={stat.label}
                  title={stat.title}
                  className="bg-[var(--mm-bg)] border border-[var(--mm-border)]/70 py-1.5 px-1 mm-radius"
                >
                  <div className="text-[9px] text-[var(--mm-fg-muted)]">{stat.label}</div>
                  <div className="text-xs font-semibold tabular-nums" style={{ color: stat.color }}>
                    {stat.flashTone ? (
                      <FlashNumber
                        value={stat.val}
                        tone={stat.flashTone}
                        onlyOnIncrease={stat.onlyOnIncrease}
                        data-testid={stat.testId}
                      />
                    ) : (
                      stat.val.toLocaleString()
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Thermal Guard Cooling Down Banner */}
          {thermalStatus?.state === 'throttled' && (
            <div
              data-testid="pipeline-thermal-banner"
              role="status"
              className="border border-rose-500/50 bg-rose-500/12 p-3 mm-radius space-y-2 text-xs"
            >
              <div className="flex items-start gap-2 font-semibold text-rose-300">
                <Thermometer className="w-4 h-4 shrink-0 mt-0.5 text-rose-400" />
                <span>{formatThermalBannerText(thermalStatus)}</span>
              </div>
              <p className="text-[11px] text-[var(--mm-fg-muted)] pl-6 leading-snug">
                Heavy background queues are paused to protect your laptop &amp; SSD and will
                auto-resume once temperatures drop. You can also toggle or tune limits anytime in{' '}
                {onOpenThermalSettings ? (
                  <button
                    type="button"
                    data-testid="pipeline-thermal-settings-link"
                    onClick={onOpenThermalSettings}
                    className="font-medium text-rose-200 underline underline-offset-2 hover:text-white"
                  >
                    Settings → Performance
                  </button>
                ) : (
                  <span className="font-medium text-[var(--mm-fg)]">Settings → Performance</span>
                )}
                .
              </p>
              <div className="flex flex-wrap items-center gap-2 pl-6 pt-0.5">
                <button
                  type="button"
                  data-testid="pipeline-thermal-raise-btn"
                  disabled={busyKey !== null || !canRaiseCpuGpuLimit}
                  onClick={() => void handleRaiseThermalLimit()}
                  className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-rose-400/55 bg-rose-500/20 hover:bg-rose-500/30 text-rose-100 mm-radius transition-colors disabled:opacity-50"
                >
                  {busyKey === 'thermal-raise'
                    ? 'Raising…'
                    : canRaiseCpuGpuLimit
                      ? `Raise Limit to ${nextCpuGpuLimit}°C`
                      : 'Limit at 95°C Max'}
                </button>
                <button
                  type="button"
                  data-testid="pipeline-thermal-disable-btn"
                  disabled={busyKey !== null}
                  onClick={() => void handleDisableThermalGuard()}
                  className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-rose-400/60 bg-[var(--mm-bg)]/85 text-[var(--mm-fg)] hover:text-rose-200 mm-radius transition-colors disabled:opacity-50"
                >
                  {busyKey === 'thermal-disable' ? 'Turning Off…' : 'Turn Off Thermal Guard'}
                </button>
              </div>
              {thermalActionError && (
                <p
                  data-testid="pipeline-thermal-action-error"
                  className="text-[11px] text-rose-300 pl-6"
                >
                  {thermalActionError}
                </p>
              )}
            </div>
          )}

          {/* System Health & Live Thermals Strip */}
          {(status?.system_health || hasThermalCardInfo) && (
            <div
              data-testid="pipeline-system-health"
              className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/80 p-3 mm-radius space-y-2 text-[11px]"
            >
              {status?.system_health && (
                <div className="flex items-center justify-between gap-2 font-mono-tabular">
                  <span className="inline-flex items-center gap-1">
                    {status.system_health.on_ac_power ? (
                      <BatteryCharging className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                    ) : (
                      <BatteryWarning className="w-3.5 h-3.5 text-[var(--mm-warning)]" />
                    )}
                    <span>
                      {status.system_health.on_ac_power
                        ? 'Plugged In'
                        : `Battery${status.system_health.battery_pct !== null ? ` ${status.system_health.battery_pct}%` : ''}`}
                    </span>
                  </span>
                  <span className="inline-flex items-center gap-1 text-[var(--mm-fg-muted)]">
                    <HardDrive className="w-3 h-3" />
                    <span>{status.system_health.disk_free_gib.toFixed(0)} GiB free</span>
                  </span>
                  <span className="text-[var(--mm-fg-muted)]">
                    Memory {status.system_health.ram_used_pct.toFixed(0)}%
                  </span>
                </div>
              )}

              {thermalStatus && (thermalReadoutParts.length > 0 || thermalStatus.state === 'warm') && (
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-[var(--mm-border)]/50 font-mono-tabular">
                  {thermalReadoutParts.length > 0 && (
                    <span
                      data-testid="pipeline-thermal-readout"
                      title={thermalTooltipParts.join(' · ') || undefined}
                      className={`inline-flex items-center gap-1 font-medium ${thermalToneClass(thermalStatus.state)}`}
                    >
                      <Thermometer className="w-3 h-3 shrink-0" />
                      <span>{thermalReadoutParts.join(' · ')}</span>
                    </span>
                  )}
                  {thermalStatus.state === 'warm' && (
                    <span
                      data-testid="pipeline-thermal-warm-indicator"
                      title={`Local AI cool-down ${thermalStatus.effective_vlm_cooldown_seconds.toFixed(1)}s · adaptive CPU boost held at baseline`}
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-sans font-medium rounded border border-amber-500/45 bg-amber-500/15 text-amber-300"
                    >
                      Warm — pacing Local AI
                    </span>
                  )}
                </div>
              )}

              {status?.system_health && status.system_health.warnings.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {status.system_health.warnings.map((w, idx) => (
                    <span
                      key={idx}
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]"
                    >
                      <AlertTriangle className="w-3 h-3 shrink-0" />
                      <span>{w}</span>
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Local AI Server Connection Card */}
          <div className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/80 p-3 mm-radius space-y-1.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <Server className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Local AI Server (llama-server)</span>
              </div>
              {status?.llama_status ? (
                <span
                  className={`px-1.5 py-0.5 text-[10px] font-medium rounded border ${
                    status.llama_status.reachable
                      ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                      : 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
                  }`}
                >
                  {status.llama_status.reachable ? 'Connected' : 'Offline'}
                </span>
              ) : (
                <span className="text-[10px] text-[var(--mm-fg-muted)]">
                  Checking…
                </span>
              )}
            </div>

            {status?.llama_status && (
              <div className="space-y-1 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                <div className="truncate">{status.llama_status.base_url}</div>
                <div className="flex items-center gap-1.5">
                  <Cpu className="w-3 h-3 text-[var(--mm-fg-muted)] shrink-0" />
                  <span className="text-[var(--mm-fg)] truncate">
                    {status.llama_status.active_model ?? 'No model currently loaded'}
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* Task Queues List */}
          <div className="space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Task Queues
            </div>

            {displayLanes.map((meta) => {
              const data = laneMap.get(meta.lane) ?? {
                lane: meta.lane,
                state: 'running',
                concurrency_limit: 1,
                circuit_state: 'closed',
                queued: 0,
                running: 0,
                succeeded: 0,
                failed: 0,
              };
              const paused = isLanePaused(data.state);
              const isThermalPaused = paused && thermalPausedSet.has(meta.lane);
              const expiredQueued = data.expired_queued ?? 0;
              const cloudCoveredQueued = data.cloud_covered_queued ?? 0;
              const circuit = circuitBadge(
                data.circuit_state,
                meta.lane,
                data.running,
                paused,
                expiredQueued,
              );
              const circuitOpenPaused =
                data.state === 'paused_circuit_breaker' && data.circuit_state === 'open';
              const laneDone = data.succeeded ?? 0;
              const laneTotal = laneDone + data.queued + data.running;
              const lanePct =
                laneTotal > 0 ? Math.min(100, Math.max(0, (laneDone / laneTotal) * 100)) : 0;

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

                  <div className="flex items-center justify-between gap-2 pt-1 border-t border-[var(--mm-border)]/60 text-[11px]">
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono-tabular tabular-nums text-[var(--mm-fg-muted)]">
                      <span>
                        Done:{' '}
                        <strong className="text-[var(--mm-success)] tabular-nums">
                          <FlashNumber
                            value={laneDone}
                            tone="success"
                            onlyOnIncrease
                            data-testid={`pipeline-lane-${meta.lane}-done`}
                          />
                        </strong>
                      </span>
                      <span>
                        Queued:{' '}
                        <strong className="text-[var(--mm-fg)] tabular-nums">
                          <FlashNumber
                            value={data.queued}
                            tone="accent"
                            data-testid={`pipeline-lane-${meta.lane}-queued`}
                          />
                        </strong>
                      </span>
                      <span className="inline-flex items-center gap-1">
                        {data.running > 0 && (
                          <span
                            data-testid={`pipeline-lane-${meta.lane}-active-dot`}
                            className="relative flex h-1.5 w-1.5 shrink-0"
                            aria-hidden="true"
                          >
                            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-[var(--mm-success)] opacity-75 motion-reduce:hidden" />
                            <span className="relative inline-flex rounded-full h-1.5 w-1.5 bg-[var(--mm-success)]" />
                          </span>
                        )}
                        <span>
                          Active:{' '}
                          <strong className="text-[var(--mm-accent)] tabular-nums">
                            <FlashNumber
                              value={data.running}
                              tone="accent"
                              data-testid={`pipeline-lane-${meta.lane}-active`}
                            />
                          </strong>
                          /{data.concurrency_limit.toLocaleString()}
                        </span>
                      </span>
                      <span>
                        Failed:{' '}
                        <strong
                          className={`tabular-nums ${
                            data.failed > 0 ? 'text-[var(--mm-danger)]' : 'text-[var(--mm-fg)]'
                          }`}
                        >
                          {data.failed.toLocaleString()}
                        </strong>
                      </span>
                    </div>

                    <div className="flex items-center gap-1.5 shrink-0">
                      {paused && !circuitOpenPaused && (
                        <span
                          data-testid={
                            isThermalPaused ? `pipeline-lane-${meta.lane}-cooling-badge` : undefined
                          }
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border ${
                            isThermalPaused
                              ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                              : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                          }`}
                        >
                          {isThermalPaused && <Thermometer className="w-2.5 h-2.5" />}
                          {pausedBadgeLabel(data.state, meta.lane, isThermalPaused)}
                        </span>
                      )}
                      {(!paused || data.circuit_state !== 'closed') && (
                        <span
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border ${circuit.cls}`}
                        >
                          {(data.circuit_state === 'open' || circuit.warning) && (
                            <AlertTriangle className="w-2.5 h-2.5" />
                          )}
                          {circuit.label}
                        </span>
                      )}
                    </div>
                  </div>

                  {meta.lane === 'cloud_optin' && expiredQueued > 0 && (
                    <div
                      data-testid="pipeline-lane-cloud_optin-expired-notice"
                      className="flex flex-col gap-1.5 pt-1 text-[10px] text-[var(--mm-warning)] leading-snug"
                    >
                      <div className="flex items-start gap-1.5">
                        <AlertTriangle className="w-3 h-3 shrink-0 mt-0.5" />
                        <span>
                          {expiredQueued.toLocaleString()} queued Cloud AI{' '}
                          {expiredQueued === 1 ? 'task has' : 'tasks have'} an expired approval and
                          will not run until re-approved or cleared.
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 pl-4">
                        <button
                          type="button"
                          data-testid="cloud-expired-clear-btn"
                          disabled={busyKey !== null}
                          onClick={() => void handleClearExpiredCloud()}
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] hover:border-[var(--mm-danger)] hover:text-[var(--mm-danger)] mm-radius transition-colors disabled:opacity-50"
                        >
                          <Trash2 className="w-2.5 h-2.5" />
                          <span>
                            {busyKey === 'clear-expired-cloud' ? 'Clearing…' : 'Clear Expired'}
                          </span>
                        </button>
                        {handleReapproveCloud && (
                          <button
                            type="button"
                            data-testid="cloud-expired-reapprove-btn"
                            disabled={busyKey !== null}
                            onClick={handleReapproveCloud}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius transition-colors disabled:opacity-50"
                          >
                            <Sparkles className="w-2.5 h-2.5" />
                            <span>Re-approve</span>
                          </button>
                        )}
                      </div>
                    </div>
                  )}

                  {cloudCoveredQueued > 0 && (
                    <div
                      data-testid={`pipeline-lane-${meta.lane}-cloud-covered-notice`}
                      title="These local tagging tasks are already queued or running in Cloud AI and are not double-counted above. If Cloud AI is cancelled, they return to Local AI automatically."
                      className="flex items-center gap-1.5 pt-0.5 text-[10px] text-[var(--mm-fg-muted)]"
                    >
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-[var(--mm-accent)]/30 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] font-mono-tabular tabular-nums">
                        <Sparkles className="w-2.5 h-2.5 shrink-0" />
                        <span>{cloudCoveredQueued.toLocaleString()} handled by Cloud AI</span>
                      </span>
                    </div>
                  )}

                  {laneTotal > 0 && (
                    <div
                      data-testid={`pipeline-lane-${meta.lane}-progress`}
                      className="flex items-center gap-2 pt-0.5"
                    >
                      <div
                        role="progressbar"
                        aria-label={`${meta.label} progress`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Math.round(lanePct)}
                        className="h-1 flex-1 rounded-full bg-[var(--mm-bg-elevated)] overflow-hidden"
                      >
                        <div
                          className="h-full rounded-full bg-[var(--mm-success)] transition-[width] duration-500 ease-out"
                          style={{ width: `${lanePct}%` }}
                        />
                      </div>
                      <span className="font-mono-tabular tabular-nums text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                        {laneDone === laneTotal ? '100%' : `${lanePct.toFixed(1)}%`}
                      </span>
                    </div>
                  )}

                  {meta.lane === 'vlm_local' && data.queued > 0 && onAccelerateCloudTagging && (
                    <div
                      data-testid="pipeline-vlm-cloud-accelerate"
                      className="pt-2 border-t border-[var(--mm-border)]/60 flex items-center justify-between gap-2.5"
                    >
                      <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug">
                        Local AI processes 1 photo at a time on your GPU; Cloud AI can process
                        batches in parallel.
                      </p>
                      <button
                        type="button"
                        data-testid="pipeline-accelerate-cloud-btn"
                        onClick={onAccelerateCloudTagging}
                        className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius transition-colors"
                      >
                        <Sparkles className="w-3 h-3" />
                        <span>Accelerate with Cloud AI</span>
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Expandable Failed Tasks (Stopped Retrying) Section */}
          <div
            data-testid="pipeline-dead-letter"
            className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/70 mm-radius overflow-hidden"
          >
            <div className="px-3 py-2 flex items-center justify-between gap-2 hover:bg-[var(--mm-bg-elevated)]/60">
              <button
                type="button"
                onClick={() => setDeadLetterOpen((o) => !o)}
                title="Tasks that failed multiple times and were set aside so they don't block the queue. You can retry or dismiss them anytime."
                className="min-w-0 flex-1 flex items-center gap-1.5 text-left text-xs font-medium"
              >
                {deadLetterOpen ? (
                  <ChevronDown className="w-3.5 h-3.5 shrink-0" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5 shrink-0" />
                )}
                <span className="truncate">Failed Tasks (Stopped Retrying)</span>
                <span
                  className={`font-mono-tabular tabular-nums text-[10px] px-1.5 py-0.5 rounded shrink-0 ${
                    deadLetterCount > 0
                      ? 'bg-[var(--mm-danger)]/20 text-[var(--mm-danger)]'
                      : 'bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]'
                  }`}
                >
                  {deadLetterCount.toLocaleString()}
                </span>
              </button>

              {(deadLetterCount > 0 || deadLetterJobs.length > 0) && (
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    data-testid="dead-letter-retry-all"
                    disabled={busyKey !== null}
                    onClick={() =>
                      void runAction('retry-all-dead-letter', async () => {
                        await apiClient.retryAllDeadLetterJobs();
                        setDeadLetterJobs([]);
                        await onRefresh();
                      })
                    }
                    title="Re-queue all failed tasks"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 rounded disabled:opacity-50"
                  >
                    <RotateCcw className="w-2.5 h-2.5" />
                    <span>Retry All</span>
                  </button>
                  <button
                    type="button"
                    data-testid="dead-letter-dismiss-all"
                    disabled={busyKey !== null}
                    onClick={() =>
                      void runAction('dismiss-all-dead-letter', async () => {
                        await apiClient.dismissAllDeadLetterJobs();
                        setDeadLetterJobs([]);
                        await onRefresh();
                      })
                    }
                    title="Dismiss all failed tasks"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] hover:border-[var(--mm-danger)] rounded disabled:opacity-50"
                  >
                    <Trash2 className="w-2.5 h-2.5" />
                    <span>Dismiss All</span>
                  </button>
                </div>
              )}
            </div>

            {deadLetterOpen && (
              <div className="border-t border-[var(--mm-border)] p-2.5 space-y-2 text-xs">
                <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                  Tasks that failed multiple times and were set aside so they don&apos;t block the
                  queue. You can retry or dismiss them anytime.
                </p>
                {loadingDeadLetter && deadLetterJobs.length === 0 ? (
                  <div className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] py-2 text-center">
                    Loading failed tasks…
                  </div>
                ) : deadLetterJobs.length === 0 ? (
                  <div className="text-[11px] text-[var(--mm-fg-muted)] py-2 text-center">
                    No failed tasks.
                  </div>
                ) : (
                  deadLetterJobs.map((job) => (
                    <div
                      key={job.id}
                      data-testid={`dead-letter-job-${job.id}`}
                      className="p-2 border border-[var(--mm-border)]/70 bg-[var(--mm-bg-elevated)]/60 mm-radius space-y-1.5"
                    >
                      <div className="flex items-center justify-between gap-2 text-[11px]">
                        <span className="font-semibold text-[var(--mm-fg)]">
                          {formatJobType(job.job_type)} · {formatLaneLabel(job.lane)}
                        </span>
                        <span className="text-[var(--mm-danger)] shrink-0">
                          {formatErrorCode(job.error_code)} ({job.attempts}{' '}
                          {job.attempts === 1 ? 'attempt' : 'attempts'})
                        </span>
                      </div>
                      {job.asset_filename &&
                        (job.asset_id != null && onOpenAssetById ? (
                          <button
                            type="button"
                            data-testid={`dead-letter-filename-${job.id}`}
                            title="Open photo in Loupe"
                            onClick={() => onOpenAssetById(job.asset_id!)}
                            className="block max-w-full text-left text-[11px] font-mono-tabular text-[var(--mm-accent)] hover:underline truncate cursor-pointer"
                          >
                            {job.asset_filename}
                          </button>
                        ) : (
                          <div
                            data-testid={`dead-letter-filename-${job.id}`}
                            title={job.asset_rel_path ?? job.asset_filename}
                            className="text-[11px] font-mono-tabular text-[var(--mm-fg)]/90 truncate"
                          >
                            {job.asset_filename}
                          </div>
                        ))}
                      {job.last_error && (() => {
                        const expanded = Boolean(expandedErrorIds[job.id]);
                        return (
                          <button
                            type="button"
                            data-testid={`dead-letter-error-${job.id}`}
                            aria-expanded={expanded}
                            title={expanded ? 'Click to collapse error details' : 'Click to expand full error details'}
                            onClick={() =>
                              setExpandedErrorIds((prev) => ({
                                ...prev,
                                [job.id]: !prev[job.id],
                              }))
                            }
                            className="w-full text-left text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors cursor-pointer"
                          >
                            <span
                              className={
                                expanded
                                  ? 'block whitespace-pre-wrap break-all font-mono-tabular'
                                  : 'line-clamp-2 break-words'
                              }
                            >
                              {job.last_error}
                            </span>
                            {job.last_error.length > 90 && (
                              <span className="inline-block mt-0.5 text-[10px] text-[var(--mm-accent)]">
                                {expanded ? 'Show less' : 'Show full error'}
                              </span>
                            )}
                          </button>
                        );
                      })()}
                      <div className="flex items-center justify-end gap-1.5">
                        <button
                          type="button"
                          disabled={busyKey !== null}
                          onClick={() =>
                            void runAction(`retry-${job.id}`, async () => {
                              await apiClient.retryJob(job.id);
                              setDeadLetterJobs((prev) => prev.filter((j) => j.id !== job.id));
                              await onRefresh();
                            })
                          }
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 rounded"
                        >
                          <RotateCcw className="w-3 h-3" />
                          <span>Retry</span>
                        </button>
                        <button
                          type="button"
                          disabled={busyKey !== null}
                          onClick={() =>
                            void runAction(`cancel-${job.id}`, async () => {
                              await apiClient.cancelJob(job.id);
                              setDeadLetterJobs((prev) => prev.filter((j) => j.id !== job.id));
                              await onRefresh();
                            })
                          }
                          className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] hover:border-[var(--mm-danger)] rounded"
                        >
                          <Trash2 className="w-3 h-3" />
                          <span>Dismiss</span>
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
