"""Multi-lane threaded worker supervisor with ~1s settings_version hot-reload, heartbeats, reaper, and clean shutdown."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import (
    clear_worker_effective_concurrency,
    clear_worker_thermal_status,
    current_time_ms,
    enqueue_job,
    has_active_remote_gpu_workload,
    heartbeat_job,
    pause_lane_for_reason,
    reap_expired_cloud_approvals,
    reap_stale_leases,
    resume_lane_for_reason,
    resume_transient_paused_lanes,
    set_lane_pause_reason,
    set_worker_effective_concurrency,
    set_worker_thermal_status,
)
from mirrormere.db.queries.settings import get_settings_version
from mirrormere.models import SystemHealthOut, ThermalStateValue, ThermalStatusOut
from mirrormere.ops.backup import get_system_health, run_idle_maintenance
from mirrormere.worker.handlers.cloud_gemini import CloudTransport
from mirrormere.worker.handlers.faces import FaceEngine, clear_face_engine_caches
from mirrormere.worker.handlers.metadata import ExifToolPool
from mirrormere.worker.handlers.scanner import LibraryWatcher
from mirrormere.worker.handlers.video_intel import clear_whisper_cache
from mirrormere.worker.handlers.vlm_local import (
    DEFAULT_LLAMA_BASE_URL,
    _read_setting_with_aliases,
)
from mirrormere.worker.queue import JobExecutionContext, process_one_job
from mirrormere.worker.thermals import ThermalSnapshot, read_system_thermals

logger = logging.getLogger(__name__)

SUPERVISOR_DEFAULT_LANES: tuple[str, ...] = (
    "ui_urgent",
    "ingest_fast",
    "thumbs",
    "visual_embed_cpu",
    "face_cpu",
    "ocr_cpu",
    "audio_cpu",
    "vlm_local",
    "cloud_optin",
)

BATTERY_GOVERNED_LANES: tuple[str, ...] = (
    "visual_embed_cpu",
    "face_cpu",
    "ocr_cpu",
    "audio_cpu",
    "vlm_local",
)
_BATTERY_PAUSED_LANES: tuple[str, ...] = BATTERY_GOVERNED_LANES
THERMAL_GOVERNED_LANES: tuple[str, ...] = BATTERY_GOVERNED_LANES

THERMAL_DEFAULT_MAX_CPU_GPU_C = 85
THERMAL_MAX_CPU_GPU_CEILING_C = 95
THERMAL_CPU_GPU_HYSTERESIS_C = 8
THERMAL_CPU_GPU_DEBOUNCE_TICKS = 2
THERMAL_NVME_HYSTERESIS_C = 6
THERMAL_WARM_MARGIN_C = 6
THERMAL_QUIET_MIN_VLM_COOLDOWN_S = 6.0
THERMAL_WARM_MIN_VLM_COOLDOWN_S = 4.0

# CPU-bound background lanes observed for idle-CPU sharing (excludes GPU vlm_local & network cloud_optin)
ADAPTIVE_CPU_PEER_LANES: tuple[str, ...] = (
    "ingest_fast",
    "thumbs",
    "visual_embed_cpu",
    "face_cpu",
    "ocr_cpu",
    "audio_cpu",
)
# Priority-ordered CPU lanes eligible to borrow idle CPU headroom when plugged in
ADAPTIVE_BOOSTABLE_LANES: tuple[str, ...] = (
    "face_cpu",
    "visual_embed_cpu",
    "ocr_cpu",
    "thumbs",
)
_BASELINE_THREADS_PER_SLOT: dict[str, int] = {
    "face_cpu": 4,
    "visual_embed_cpu": 4,
    "ocr_cpu": 3,
    "thumbs": 2,
    "audio_cpu": 4,
    "ingest_fast": 1,
}
_ADAPTIVE_PUBLISH_HEARTBEAT_S = 15.0


def compute_adaptive_cpu_budget(cpu_count: int | None = None) -> int:
    """Compute safe background CPU thread budget reserving desktop/UI/llama-server headroom.

    Reserves at least 25% of logical threads (minimum 4 threads on >4-thread hosts, or 2 threads
    on <=4-thread hosts) so desktop responsiveness and small laptops never oversubscribe.
    """
    cpus = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 4)))
    if cpus <= 4:
        return max(1, cpus - 2)
    reserved = max(4, math.ceil(cpus * 0.25))
    return max(2, cpus - reserved)


def _adaptive_boost_slot_cost(lane: str, budget: int) -> int:
    if lane == "face_cpu":
        return 3 if budget >= 18 else 2
    if lane in ("visual_embed_cpu", "ocr_cpu"):
        return 3
    if lane == "thumbs":
        return 2
    return _BASELINE_THREADS_PER_SLOT.get(lane, 2)


def compute_adaptive_lane_caps(cpu_count: int | None = None) -> dict[str, int]:
    """Return proportional per-lane concurrency ceilings scaled by host logical CPU count."""
    budget = compute_adaptive_cpu_budget(cpu_count)
    face_cost = _adaptive_boost_slot_cost("face_cpu", budget)
    return {
        "face_cpu": min(6, max(1, budget // face_cost)),
        "visual_embed_cpu": min(6, max(1, budget // 3)),
        "ocr_cpu": min(4, max(1, budget // 3)),
        "thumbs": min(8, max(1, budget // 2)),
    }


def compute_face_runtime_tuning(
    *,
    effective_face_slots: int,
    baseline_face_slots: int,
    configured_face_threads: int,
    cpu_count: int | None = None,
) -> tuple[int | None, int]:
    """Return `(intra_op_threads_override, engine_pool_size)` for `face_cpu`.

    When boosted above baseline, caps intra-op threads per slot to fit the adaptive CPU
    budget (e.g. 6 slots x 3 threads on a 24-thread host; 6 slots x 2 threads on a 16-thread
    host) and uses a bounded 2-session ORT pool for >= 4 slots to eliminate session contention
    without excessive RAM bloat.
    """
    if effective_face_slots <= baseline_face_slots:
        return None, 1
    budget = compute_adaptive_cpu_budget(cpu_count)
    per_slot = max(1, budget // max(1, int(effective_face_slots)))
    tuned_threads = max(1, min(max(1, int(configured_face_threads)), per_slot))
    pool_size = 2 if effective_face_slots >= 4 else 1
    return tuned_threads, pool_size


def evaluate_thermal_state(
    snapshot: ThermalSnapshot,
    *,
    previous_state: ThermalStateValue = "normal",
    guard_enabled: bool = True,
    max_cpu_gpu_c: int = THERMAL_DEFAULT_MAX_CPU_GPU_C,
    max_nvme_c: int = 58,
    compute_hot_ticks: int | None = None,
    required_compute_hot_ticks: int = THERMAL_CPU_GPU_DEBOUNCE_TICKS,
) -> tuple[ThermalStateValue, str | None]:
    """Evaluate thermal governor state (`normal` | `warm` | `throttled`) with hysteresis and CPU/GPU spike debounce."""
    if not guard_enabled:
        return "normal", None

    resume_cpu_gpu_c = max_cpu_gpu_c - THERMAL_CPU_GPU_HYSTERESIS_C
    resume_nvme_c = max_nvme_c - THERMAL_NVME_HYSTERESIS_C
    warm_cpu_gpu_c = max_cpu_gpu_c - THERMAL_WARM_MARGIN_C
    warm_nvme_c = max_nvme_c - THERMAL_WARM_MARGIN_C

    compute_temp = snapshot.max_compute_temp_c
    nvme_temp = snapshot.nvme_temp_c

    compute_hot_raw = compute_temp is not None and compute_temp >= float(max_cpu_gpu_c)
    min_ticks = max(1, int(required_compute_hot_ticks))
    effective_hot_ticks = (
        (min_ticks if compute_hot_raw else 0)
        if compute_hot_ticks is None
        else max(0, int(compute_hot_ticks))
    )
    compute_hot = compute_hot_raw and (
        previous_state == "throttled" or effective_hot_ticks >= min_ticks
    )
    nvme_hot = nvme_temp is not None and nvme_temp >= float(max_nvme_c)

    compute_still_cooling = (
        previous_state == "throttled"
        and compute_temp is not None
        and compute_temp > float(resume_cpu_gpu_c)
    )
    nvme_still_cooling = (
        previous_state == "throttled"
        and nvme_temp is not None
        and nvme_temp > float(resume_nvme_c)
    )

    if compute_hot or nvme_hot or compute_still_cooling or nvme_still_cooling:
        parts: list[str] = []
        if nvme_temp is not None and (nvme_hot or nvme_still_cooling):
            parts.append(f"SSD {nvme_temp:.0f}°C (resumes at {resume_nvme_c}°C)")
        if compute_temp is not None and (compute_hot or compute_still_cooling):
            parts.append(f"CPU/GPU {compute_temp:.0f}°C (resumes at {resume_cpu_gpu_c}°C)")
        detail = ", ".join(parts) if parts else "temperature ceiling reached"
        return "throttled", f"Cooling down — {detail}"

    compute_warm = compute_temp is not None and compute_temp >= float(warm_cpu_gpu_c)
    nvme_warm = nvme_temp is not None and nvme_temp >= float(warm_nvme_c)
    if compute_warm or nvme_warm:
        return "warm", "Warm — pacing Local AI & holding CPU boost"

    return "normal", None


def compute_effective_vlm_cooldown_seconds(
    *,
    base_cooldown_s: float,
    thermal_state: ThermalStateValue,
    thermal_guard_enabled: bool,
    performance_profile: str,
) -> float:
    """Compute effective inter-photo cool-down delay for Local AI (`vlm_local`)."""
    effective = max(0.0, min(30.0, float(base_cooldown_s)))
    if performance_profile.strip().lower() == "quiet":
        effective = max(effective, THERMAL_QUIET_MIN_VLM_COOLDOWN_S)
    if thermal_guard_enabled and thermal_state == "warm":
        effective = max(effective * 2.0, THERMAL_WARM_MIN_VLM_COOLDOWN_S)
    return round(effective, 2)


def compute_adaptive_lane_targets(
    *,
    lanes: Sequence[str],
    baseline_concurrencies: Mapping[str, int],
    lane_states: Mapping[str, str],
    lane_activity: Mapping[str, tuple[int, int]],
    on_ac_power: bool,
    performance_profile: str,
    manual_overrides: AbstractSet[str] = frozenset(),
    battery_paused_lanes: AbstractSet[str] = frozenset(),
    thermal_paused_lanes: AbstractSet[str] = frozenset(),
    thermal_state: str = "normal",
    vlm_local_active: bool = False,
    viewer_active: bool = False,
    cpu_count: int | None = None,
) -> dict[str, int]:
    """Compute effective per-lane concurrency targets redistributing idle CPU headroom.

    - Never boosts on battery, in `quiet` performance profile, in `warm`/`throttled`
      thermal states, when `vlm_local` is actively running (no-double-heat coordination),
      when an interactive Loupe viewer is active (`viewer_active`),
      or for manually overridden / non-running lanes.
    - When `viewer_active` is True, politely caps heavy background CPU analysis lanes
      (`face_cpu`, `visual_embed_cpu`, `ocr_cpu`, `audio_cpu`) to 1 slot unless manually overridden.
    - Never drops a lane below its configured baseline concurrency otherwise.
    - Never boosts a lane above its active + queued work demand or CPU-scaled cap.
    """
    targets: dict[str, int] = {
        lane: max(1, int(baseline_concurrencies.get(lane, 1))) for lane in lanes
    }
    if viewer_active:
        for lane in ("face_cpu", "visual_embed_cpu", "ocr_cpu", "audio_cpu"):
            if lane in targets and lane not in manual_overrides:
                targets[lane] = 1
        return targets
    if (
        not on_ac_power
        or performance_profile.strip().lower() == "quiet"
        or thermal_state in ("warm", "throttled")
        or vlm_local_active
    ):
        return targets

    budget = compute_adaptive_cpu_budget(cpu_count)
    caps = compute_adaptive_lane_caps(cpu_count)

    busy_cpu_lanes: list[str] = []
    for lane in ADAPTIVE_CPU_PEER_LANES:
        if lane_states.get(lane, "running") != "running":
            continue
        if lane in battery_paused_lanes or lane in thermal_paused_lanes:
            continue
        queued_cnt, active_cnt = lane_activity.get(lane, (0, 0))
        if (queued_cnt + active_cnt) > 0:
            busy_cpu_lanes.append(lane)

    if not busy_cpu_lanes:
        return targets

    lane_set = set(lanes)
    eligible_boost = [
        lane
        for lane in ADAPTIVE_BOOSTABLE_LANES
        if lane in lane_set
        and lane in busy_cpu_lanes
        and lane not in manual_overrides
    ]
    if not eligible_boost:
        return targets

    # Fast path: exactly one CPU-bound lane is busy and all peer CPU lanes are idle.
    if len(busy_cpu_lanes) == 1 and busy_cpu_lanes[0] == eligible_boost[0]:
        sole_lane = eligible_boost[0]
        baseline = targets[sole_lane]
        queued_cnt, active_cnt = lane_activity.get(sole_lane, (0, 0))
        demand = max(baseline, queued_cnt + active_cnt)
        cap = max(baseline, caps.get(sole_lane, baseline))
        targets[sole_lane] = max(baseline, min(cap, demand))
        return targets

    # Multiple CPU lanes busy: reserve each busy peer's baseline thread demand first,
    # then share any remaining surplus round-robin across eligible boostable lanes.
    baseline_used = sum(
        max(1, int(baseline_concurrencies.get(lane, 1))) * _BASELINE_THREADS_PER_SLOT.get(lane, 2)
        for lane in busy_cpu_lanes
    )
    surplus = budget - baseline_used
    if surplus <= 0:
        return targets

    max_targets: dict[str, int] = {}
    for lane in eligible_boost:
        baseline = targets[lane]
        queued_cnt, active_cnt = lane_activity.get(lane, (0, 0))
        demand = max(baseline, queued_cnt + active_cnt)
        cap = max(baseline, caps.get(lane, baseline))
        max_targets[lane] = max(baseline, min(cap, demand))

    progressed = True
    while progressed and surplus > 0:
        progressed = False
        for lane in eligible_boost:
            if targets[lane] >= max_targets[lane]:
                continue
            cost = _adaptive_boost_slot_cost(lane, budget)
            if surplus >= cost:
                targets[lane] += 1
                surplus -= cost
                progressed = True

    return targets


@dataclass(frozen=True, slots=True)
class WorkerRuntimeConfig:
    """Live snapshot of runtime settings hot-reloaded via `settings_version`."""

    settings_version: int
    llama_base_url: str = DEFAULT_LLAMA_BASE_URL
    vlm_backfill_policy: str = "prefer_loaded_vision"
    vlm_pinned_model: str = "qwen/qwen3.5-4b"
    vlm_allow_model_swap: bool = False
    vlm_yield_on_busy: bool = True
    vlm_missing_gps_fallback: bool = True
    proxy_cache_max_gib: float = 30.0
    face_cpu_threads: int = 4
    performance_profile: str = "auto"
    pause_on_battery: bool = True
    offline_mode: bool = False
    thermal_guard_enabled: bool = True
    thermal_max_cpu_gpu_c: int = THERMAL_DEFAULT_MAX_CPU_GPU_C
    thermal_max_nvme_c: int = 58
    vlm_cooldown_seconds: float = 3.0
    lane_concurrencies: dict[str, int] = field(default_factory=dict)
    lane_states: dict[str, str] = field(default_factory=dict)
    manual_lane_overrides: frozenset[str] = field(default_factory=frozenset)


def _apply_best_effort_nice(increment: int = 10) -> None:
    """Lower worker scheduling priority without failing in restricted containers/platforms."""
    if not hasattr(os, "nice"):
        return
    try:
        os.nice(increment)
    except OSError as exc:
        logger.debug("Skipping os.nice(%d): %s", increment, exc)


@dataclass(slots=True)
class _ActiveLease:
    job_id: int
    worker_id: str
    lease_ttl_ms: int


class _LaneWorkerSlot:
    """Single stoppable thread working one concurrency slot of a lane."""

    def __init__(self, lane: str, slot_index: int, supervisor: WorkerSupervisor) -> None:
        self.lane = lane
        self.slot_index = slot_index
        self._supervisor = supervisor
        self.stop_event = threading.Event()
        self.worker_id = f"worker-{os.getpid()}-{lane}-{slot_index}"
        self.thread = threading.Thread(
            target=self._run,
            name=f"mirrormere-{lane}-{slot_index}",
            daemon=True,
        )

    def start(self) -> None:
        self.thread.start()

    def request_stop(self) -> None:
        self.stop_event.set()

    def join(self, timeout: float = 3.0) -> None:
        self.thread.join(timeout=timeout)

    def _run(self) -> None:
        sup = self._supervisor
        while not self.stop_event.is_set() and not sup.stop_event.is_set():
            if sup.is_lane_battery_paused(self.lane) or sup.is_lane_thermal_paused(self.lane):
                self.stop_event.wait(min(1.0, sup.poll_interval_s * 4))
                continue

            if self.lane == "vlm_local" and sup.should_yield_vlm_for_remote_gpu():
                self.stop_event.wait(min(2.0, max(1.0, sup.poll_interval_s * 4)))
                continue

            try:
                res = process_one_job(
                    sup.context,
                    lane=self.lane,
                    worker_id=self.worker_id,
                    on_lease_start=sup._register_lease,
                    on_lease_end=sup._unregister_lease,
                    yield_gpu_jobs=True,
                )
            except Exception as exc:
                logger.exception("Unhandled error in lane %s worker loop: %s", self.lane, exc)
                res = None

            if res is None:
                self.stop_event.wait(sup.poll_interval_s)
            elif self.lane == "vlm_local" and res.get("outcome") == "succeeded":
                sup.wait_vlm_cooldown(self.stop_event)


class WorkerSupervisor:
    """Multi-lane threaded worker supervisor with ~1s settings hot-reload, heartbeats, and lease reaper."""

    def __init__(
        self,
        db: Database,
        config: BootstrapConfig,
        *,
        lanes: Sequence[str] = SUPERVISOR_DEFAULT_LANES,
        poll_interval_s: float = 0.25,
        settings_poll_s: float = 1.0,
        reaper_interval_s: float = 30.0,
        heartbeat_interval_s: float = 15.0,
        health_poll_s: float = 30.0,
        thermal_poll_s: float = 5.0,
        idle_maintenance_interval_s: float = 3600.0,
        idle_model_evict_s: float = 600.0,
        library_sync_interval_s: float = 15.0,
        periodic_scan_interval_s: float = 300.0,
        watcher_proc_inotify_path: Path | None = None,
        watcher_proc_mounts_path: Path | None = None,
        enable_watchers: bool = True,
        apply_nice: bool = True,
        exiftool_pool_size: int = 3,
        http_client: httpx.Client | None = None,
        geonames_db_path: Path | None = None,
        embedder: Callable[[str], Any] | None = None,
        visual_image_embedder: Callable[[Path], Any] | None = None,
        visual_text_embedder: Callable[[str], Any] | None = None,
        ocr_engine: Callable[[Any], Any] | None = None,
        video_transcriber: Callable[[Path], Any] | None = None,
        face_engine: FaceEngine | None = None,
        cloud_transport: CloudTransport | None = None,
        health_provider: Callable[[], SystemHealthOut] | None = None,
        thermal_provider: Callable[[], ThermalSnapshot] | None = None,
        adaptive_scaling: bool = True,
        adaptive_scale_up_delay_s: float = 5.0,
        adaptive_scale_down_hold_s: float = 8.0,
        adaptive_cooldown_s: float = 6.0,
        cpu_count_override: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.config = config
        self.lanes = tuple(lanes)
        self.poll_interval_s = poll_interval_s
        self.settings_poll_s = settings_poll_s
        self.reaper_interval_s = reaper_interval_s
        self.heartbeat_interval_s = heartbeat_interval_s
        self.health_poll_s = health_poll_s
        self.thermal_poll_s = max(0.5, float(thermal_poll_s))
        self.idle_maintenance_interval_s = idle_maintenance_interval_s
        self.idle_model_evict_s = max(0.0, float(idle_model_evict_s))
        self.library_sync_interval_s = max(1.0, float(library_sync_interval_s))
        self.periodic_scan_interval_s = max(1.0, float(periodic_scan_interval_s))
        self._watcher_proc_inotify_path = watcher_proc_inotify_path
        self._watcher_proc_mounts_path = watcher_proc_mounts_path
        self.enable_watchers = enable_watchers
        self.apply_nice = apply_nice
        self._exiftool_pool_size = exiftool_pool_size
        self._http_client = http_client
        self._geonames_db_path = geonames_db_path
        self._embedder = embedder
        self._visual_image_embedder = visual_image_embedder
        self._visual_text_embedder = visual_text_embedder
        self._ocr_engine = ocr_engine
        self._video_transcriber = video_transcriber
        self._face_engine = face_engine
        self._cloud_transport = cloud_transport
        self._health_provider: Callable[[], SystemHealthOut] = (
            health_provider
            if health_provider is not None
            else (lambda: get_system_health(self.config))
        )
        self._thermal_provider: Callable[[], ThermalSnapshot] = (
            thermal_provider if thermal_provider is not None else read_system_thermals
        )
        self.adaptive_scaling = bool(adaptive_scaling)
        self.adaptive_scale_up_delay_s = max(0.0, float(adaptive_scale_up_delay_s))
        self.adaptive_scale_down_hold_s = max(0.0, float(adaptive_scale_down_hold_s))
        self.adaptive_cooldown_s = max(0.0, float(adaptive_cooldown_s))
        self._cpu_count_override = cpu_count_override
        self._clock = clock

        self.stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self._leases_lock = threading.Lock()
        self._active_leases: dict[int, _ActiveLease] = {}
        self._lane_slots: dict[str, list[_LaneWorkerSlot]] = {lane: [] for lane in self.lanes}
        self._slot_counter = 0
        self._on_battery = False
        self._battery_paused_lanes: set[str] = set()
        self._thermal_state: ThermalStateValue = "normal"
        self._thermal_reason: str | None = None
        self._thermal_paused_lanes: set[str] = set()
        self._thermal_compute_hot_streak: int = 0
        self.last_system_health: SystemHealthOut | None = None
        self.last_thermal_snapshot: ThermalSnapshot | None = None
        self.last_thermal_status: ThermalStatusOut | None = None
        self._started = False

        self._exiftool_pool: ExifToolPool | None = None
        self._watcher: LibraryWatcher | None = None
        self._control_thread: threading.Thread | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self._context: JobExecutionContext | None = None
        self._runtime_config = self._load_runtime_config()
        self._effective_lane_concurrencies: dict[str, int] = {
            lane: max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
            for lane in self.lanes
        }
        self._pending_scale_up_since: dict[str, float] = {}
        self._pending_scale_down_since: dict[str, float] = {}
        self._last_contention_scale_down_at: dict[str, float] = {}
        self._last_effective_publish_at: float | None = None
        self._idle_eviction_hooks: list[Callable[[], Any]] = []
        self._last_job_activity_at: float = self._clock()
        self._last_model_evict_at: float = self._last_job_activity_at
        self._vlm_gpu_yield_cached: bool = False
        self._vlm_gpu_yield_checked_at: float = -1e9

    @property
    def runtime_config(self) -> WorkerRuntimeConfig:
        with self._state_lock:
            return self._runtime_config

    @property
    def context(self) -> JobExecutionContext:
        assert self._context is not None, "WorkerSupervisor has not been started"
        return self._context

    def active_worker_count(self, lane: str) -> int:
        with self._state_lock:
            return len(self._lane_slots.get(lane, ()))

    def effective_lane_concurrency(self, lane: str) -> int:
        with self._state_lock:
            baseline = max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
            return max(1, int(self._effective_lane_concurrencies.get(lane, baseline)))

    def is_lane_battery_paused(self, lane: str) -> bool:
        with self._state_lock:
            return lane in self._battery_paused_lanes

    def is_lane_thermal_paused(self, lane: str) -> bool:
        with self._state_lock:
            return lane in self._thermal_paused_lanes

    def should_yield_vlm_for_remote_gpu(self) -> bool:
        """Yield `vlm_local` while a remote GPU worker has active/queued CUDA denoise/export work."""
        now = self._clock()
        with self._state_lock:
            if (now - self._vlm_gpu_yield_checked_at) < 1.0:
                return self._vlm_gpu_yield_cached
        yield_now = False
        try:
            with self.db.read_conn() as rconn:
                yield_now = has_active_remote_gpu_workload(rconn)
        except Exception:
            yield_now = False
        with self._state_lock:
            self._vlm_gpu_yield_cached = yield_now
            self._vlm_gpu_yield_checked_at = now
        return yield_now

    @property
    def thermal_state(self) -> ThermalStateValue:
        with self._state_lock:
            return self._thermal_state

    def effective_vlm_cooldown_seconds(self) -> float:
        with self._state_lock:
            cfg = self._runtime_config
            return compute_effective_vlm_cooldown_seconds(
                base_cooldown_s=cfg.vlm_cooldown_seconds,
                thermal_state=self._thermal_state,
                thermal_guard_enabled=cfg.thermal_guard_enabled,
                performance_profile=cfg.performance_profile,
            )

    def wait_vlm_cooldown(
        self,
        slot_stop_event: threading.Event,
        *,
        chunk_s: float = 0.25,
    ) -> float:
        """Sleep for the effective VLM cool-down interval in small interruptible chunks.

        Returns immediately if `slot_stop_event` or `self.stop_event` is set, or if
        `vlm_local` becomes paused (by user, battery, or thermal guard).
        """
        target_s = self.effective_vlm_cooldown_seconds()
        if target_s <= 0.0:
            return 0.0

        step_max = max(0.02, float(chunk_s))
        started = self._clock()
        while True:
            if slot_stop_event.is_set() or self.stop_event.is_set():
                break
            with self._state_lock:
                vlm_state = self._runtime_config.lane_states.get("vlm_local", "running")
                vlm_paused = (
                    vlm_state != "running"
                    or "vlm_local" in self._battery_paused_lanes
                    or "vlm_local" in self._thermal_paused_lanes
                )
            if vlm_paused:
                break

            target_s = self.effective_vlm_cooldown_seconds()
            elapsed = self._clock() - started
            remaining = target_s - elapsed
            if remaining <= 0.0:
                break
            if slot_stop_event.wait(min(step_max, remaining)):
                break

        return max(0.0, self._clock() - started)

    def _build_thermal_status_locked(self, snapshot: ThermalSnapshot | None) -> ThermalStatusOut:
        cfg = self._runtime_config
        snap = snapshot if snapshot is not None else ThermalSnapshot()
        eff_cd = compute_effective_vlm_cooldown_seconds(
            base_cooldown_s=cfg.vlm_cooldown_seconds,
            thermal_state=self._thermal_state,
            thermal_guard_enabled=cfg.thermal_guard_enabled,
            performance_profile=cfg.performance_profile,
        )
        return ThermalStatusOut(
            guard_enabled=cfg.thermal_guard_enabled,
            state=self._thermal_state,
            cpu_temp_c=snap.cpu_temp_c,
            gpu_temp_c=snap.gpu_temp_c,
            nvme_temp_c=snap.nvme_temp_c,
            max_compute_temp_c=snap.max_compute_temp_c,
            max_cpu_gpu_c=cfg.thermal_max_cpu_gpu_c,
            resume_cpu_gpu_c=cfg.thermal_max_cpu_gpu_c - THERMAL_CPU_GPU_HYSTERESIS_C,
            max_nvme_c=cfg.thermal_max_nvme_c,
            resume_nvme_c=cfg.thermal_max_nvme_c - THERMAL_NVME_HYSTERESIS_C,
            vlm_cooldown_seconds=cfg.vlm_cooldown_seconds,
            effective_vlm_cooldown_seconds=eff_cd,
            paused_lanes=sorted(self._thermal_paused_lanes),
            reason=self._thermal_reason,
            captured_at=snap.captured_at or None,
        )

    def _publish_thermal_status(self, status: ThermalStatusOut) -> None:
        try:
            with self.db.write_tx() as wconn:
                set_worker_thermal_status(wconn, status, pid=os.getpid())
        except Exception as exc:
            logger.debug("Skipping worker_thermal_status publish: %s", exc)

    def _clear_thermal_status(self) -> None:
        try:
            with self.db.write_tx() as wconn:
                clear_worker_thermal_status(wconn)
        except Exception as exc:
            logger.debug("Skipping worker_thermal_status clear: %s", exc)

    def check_thermals_once(self, *, now: float | None = None) -> ThermalStatusOut:
        """Poll host thermal sensors, apply warm/throttled governance with hysteresis, and publish telemetry."""
        ts = self._clock() if now is None else float(now)
        self.reload_settings_if_changed()
        snapshot = self._thermal_provider()
        lanes_mutated = False
        state_changed = False

        with self._state_lock:
            cfg = self._runtime_config
            prev_state = self._thermal_state
            if not cfg.thermal_guard_enabled:
                self._thermal_compute_hot_streak = 0
            elif (
                snapshot.max_compute_temp_c is not None
                and snapshot.max_compute_temp_c >= float(cfg.thermal_max_cpu_gpu_c)
            ):
                self._thermal_compute_hot_streak += 1
            else:
                self._thermal_compute_hot_streak = 0

            new_state, reason = evaluate_thermal_state(
                snapshot,
                previous_state=prev_state,
                guard_enabled=cfg.thermal_guard_enabled,
                max_cpu_gpu_c=cfg.thermal_max_cpu_gpu_c,
                max_nvme_c=cfg.thermal_max_nvme_c,
                compute_hot_ticks=self._thermal_compute_hot_streak,
            )
            self.last_thermal_snapshot = snapshot
            self._thermal_state = new_state
            self._thermal_reason = reason
            state_changed = new_state != prev_state

            if new_state == "throttled":
                to_pause: list[str] = []
                with self.db.write_tx() as wconn:
                    for lane in THERMAL_GOVERNED_LANES:
                        if lane in self._thermal_paused_lanes:
                            continue
                        if lane in self._battery_paused_lanes:
                            # Already paused by battery; track thermal hold too so AC restore won't unpause while hot
                            self._thermal_paused_lanes.add(lane)
                            continue
                        if pause_lane_for_reason(wconn, lane, "thermal"):
                            to_pause.append(lane)
                if to_pause:
                    self._thermal_paused_lanes.update(to_pause)
                    lanes_mutated = True
                    logger.info(
                        "Thermal guard throttled (%s); auto-paused heavy lanes: %s",
                        reason or "ceiling reached",
                        ", ".join(to_pause),
                    )
            elif self._thermal_paused_lanes:
                to_resume = sorted(self._thermal_paused_lanes - self._battery_paused_lanes)
                still_battery = sorted(self._thermal_paused_lanes & self._battery_paused_lanes)
                if to_resume or still_battery:
                    with self.db.write_tx() as wconn:
                        for lane in to_resume:
                            resume_lane_for_reason(wconn, lane)
                        for lane in still_battery:
                            set_lane_pause_reason(wconn, lane, "battery")
                    if to_resume:
                        lanes_mutated = True
                        logger.info(
                            "Thermal guard cooled down (state=%s); auto-resumed lanes: %s",
                            new_state,
                            ", ".join(to_resume),
                        )
                self._thermal_paused_lanes.clear()

            status = self._build_thermal_status_locked(snapshot)
            self.last_thermal_status = status

        if lanes_mutated:
            self.reload_settings_if_changed()

        if self.adaptive_scaling and (
            lanes_mutated or state_changed or status.state in ("warm", "throttled")
        ):
            self.reconcile_adaptive_scaling_once(now=ts)

        self._publish_thermal_status(status)
        return status

    def check_system_health_once(self) -> SystemHealthOut:
        """Poll AC/battery health, pause heavy lanes on battery, and auto-resume only battery-paused lanes on AC."""
        self.reload_settings_if_changed()
        health = self._health_provider()
        lanes_mutated = False
        with self._state_lock:
            self.last_system_health = health
            pause_on_battery = self._runtime_config.pause_on_battery
            should_pause = pause_on_battery and (not health.on_ac_power)
            prev_on_battery = self._on_battery
            self._on_battery = not health.on_ac_power

            if should_pause:
                to_pause: list[str] = []
                with self.db.write_tx() as wconn:
                    for lane in BATTERY_GOVERNED_LANES:
                        if lane in self._battery_paused_lanes:
                            continue
                        if lane in self._thermal_paused_lanes:
                            # Already paused by thermal guard; track battery hold too so cool-down won't resume on battery
                            self._battery_paused_lanes.add(lane)
                            continue
                        if pause_lane_for_reason(wconn, lane, "battery"):
                            to_pause.append(lane)
                if to_pause:
                    self._battery_paused_lanes.update(to_pause)
                    lanes_mutated = True
                    logger.info(
                        "On battery power (%s%%); auto-paused heavy lanes: %s",
                        health.battery_pct,
                        ", ".join(to_pause),
                    )
            elif self._battery_paused_lanes:
                to_resume = sorted(self._battery_paused_lanes - self._thermal_paused_lanes)
                still_thermal = sorted(self._battery_paused_lanes & self._thermal_paused_lanes)
                if to_resume or still_thermal:
                    with self.db.write_tx() as wconn:
                        for lane in to_resume:
                            resume_lane_for_reason(wconn, lane)
                        for lane in still_thermal:
                            set_lane_pause_reason(wconn, lane, "thermal")
                    if to_resume:
                        lanes_mutated = True
                        logger.info(
                            "AC power restored or pause_on_battery disabled; auto-resumed lanes: %s",
                            ", ".join(to_resume),
                        )
                self._battery_paused_lanes.clear()

        if lanes_mutated:
            self.reload_settings_if_changed()

        if self.adaptive_scaling and (
            lanes_mutated or self._on_battery or self._on_battery != prev_on_battery
        ):
            self.reconcile_adaptive_scaling_once()

        if health.warnings:
            logger.debug("System health warnings: %s", "; ".join(health.warnings))
        return health

    def register_idle_eviction_hook(self, hook: Callable[[], Any]) -> None:
        """Register an idle model-cache eviction callback invoked when the worker is idle."""
        with self._state_lock:
            self._idle_eviction_hooks.append(hook)

    def evict_idle_model_caches(self) -> dict[str, int]:
        """Release cached local CPU AI models (Face ONNX, Whisper, Visual CLIP, OCR) when idle."""
        evicted: dict[str, int] = {}
        with contextlib.suppress(Exception):
            evicted["face_onnx"] = int(clear_face_engine_caches())
        with contextlib.suppress(Exception):
            evicted["whisper"] = int(clear_whisper_cache())
        with contextlib.suppress(Exception):
            from mirrormere.worker.handlers import visual_embed as ve_mod

            ve_count = 0
            with ve_mod._IMAGE_EMBEDDER_LOCK:
                ve_count += len(ve_mod._IMAGE_EMBEDDER_CACHE)
                ve_mod._IMAGE_EMBEDDER_CACHE.clear()
            with ve_mod._TEXT_EMBEDDER_LOCK:
                ve_count += len(ve_mod._TEXT_EMBEDDER_CACHE)
                ve_mod._TEXT_EMBEDDER_CACHE.clear()
            evicted["visual_embed"] = ve_count
        with contextlib.suppress(Exception):
            from mirrormere.worker.handlers import ocr as ocr_mod

            with ocr_mod._OCR_ENGINE_LOCK:
                had_ocr = 1 if ocr_mod._OCR_ENGINE_SINGLETON is not None else 0
                ocr_mod._OCR_ENGINE_SINGLETON = None
            evicted["ocr"] = had_ocr

        with self._state_lock:
            custom_hooks = list(self._idle_eviction_hooks)
        custom_ran = 0
        for hook in custom_hooks:
            try:
                hook()
                custom_ran += 1
            except Exception as exc:
                logger.debug("Idle model eviction hook failed: %s", exc)
        evicted["custom_hooks"] = custom_ran
        self._last_model_evict_at = self._clock()
        return evicted

    def sync_watchers_once(self) -> dict[str, Any] | None:
        """Dynamically reconcile LibraryWatcher watches with current DB libraries."""
        watcher = self._watcher
        if watcher is None:
            return None
        return watcher.sync_libraries()

    def poll_degraded_or_network_libraries_once(self) -> list[int]:
        """Enqueue periodic `scan_dir` reconciliation for degraded-inotify or SMB/NFS libraries."""
        watcher = self._watcher
        if watcher is None:
            return []
        lib_ids = watcher.libraries_requiring_polling()
        if not lib_ids:
            return []
        enqueued: list[int] = []
        with self.db.write_tx() as wconn:
            for lid in lib_ids:
                _, created = enqueue_job(
                    wconn,
                    lane="ingest_fast",
                    job_type="scan_dir",
                    dedupe_key=f"scan_dir:{lid}",
                    priority=60,
                    payload={"library_id": lid, "trigger_source": "periodic"},
                )
                if created:
                    enqueued.append(lid)
        if enqueued:
            logger.info(
                "Scheduled periodic scan reconciliation for degraded/network libraries: %s",
                enqueued,
            )
        return enqueued

    def run_idle_maintenance_if_idle(self) -> dict[str, Any] | None:
        """Run job pruning, idle model-cache eviction, PRAGMA optimize & wal_checkpoint when idle."""
        with self._leases_lock:
            if self._active_leases:
                return None
        with self.db.read_conn() as rconn:
            row = rconn.execute(
                "SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ('leased', 'running')"
            ).fetchone()
            if row is not None and int(row["cnt"]) > 0:
                return None
        evicted = self.evict_idle_model_caches()
        result = run_idle_maintenance(self.db)
        result["evicted_caches"] = evicted
        logger.info("Completed idle DB maintenance: %s", result)
        return result

    def _register_lease(self, job_id: int, worker_id: str, lease_ttl_ms: int) -> None:
        with self._leases_lock:
            self._active_leases[job_id] = _ActiveLease(
                job_id=job_id,
                worker_id=worker_id,
                lease_ttl_ms=lease_ttl_ms,
            )
        self._last_job_activity_at = self._clock()

    def _unregister_lease(self, job_id: int) -> None:
        with self._leases_lock:
            self._active_leases.pop(job_id, None)
        self._last_job_activity_at = self._clock()

    def _load_runtime_config(self) -> WorkerRuntimeConfig:
        with self.db.read_conn() as rconn:
            version = get_settings_version(rconn)
            llama_base_url = _read_setting_with_aliases(
                rconn, ("vlm_base_url", "llama_base_url"), DEFAULT_LLAMA_BASE_URL
            ).strip()
            vlm_backfill_policy = _read_setting_with_aliases(
                rconn, ("vlm_backfill_policy",), "prefer_loaded_vision"
            ).strip()
            vlm_pinned_model = _read_setting_with_aliases(
                rconn, ("vlm_pinned_model", "vlm_backfill_model"), "qwen/qwen3.5-4b"
            ).strip()
            vlm_allow_model_swap = (
                _read_setting_with_aliases(rconn, ("vlm_allow_model_swap",), "false")
                .strip()
                .lower()
                == "true"
            )
            vlm_yield_on_busy = (
                _read_setting_with_aliases(rconn, ("vlm_yield_on_busy",), "true")
                .strip()
                .lower()
                == "true"
            )
            vlm_missing_gps_fallback = (
                _read_setting_with_aliases(
                    rconn, ("vlm_missing_gps_fallback", "vlm_infer_missing_gps"), "true"
                )
                .strip()
                .lower()
                == "true"
            )
            try:
                proxy_cache_max_gib = float(
                    _read_setting_with_aliases(rconn, ("proxy_cache_max_gib",), "30")
                )
            except ValueError:
                proxy_cache_max_gib = 30.0
            try:
                face_cpu_threads = max(
                    1, int(_read_setting_with_aliases(rconn, ("face_cpu_threads",), "4"))
                )
            except ValueError:
                face_cpu_threads = 4
            performance_profile = _read_setting_with_aliases(
                rconn, ("performance_profile",), "auto"
            ).strip()
            pause_on_battery = (
                _read_setting_with_aliases(rconn, ("pause_on_battery",), "true")
                .strip()
                .lower()
                == "true"
            )
            offline_mode = (
                _read_setting_with_aliases(rconn, ("offline_mode",), "false")
                .strip()
                .lower()
                == "true"
            )
            thermal_guard_enabled = (
                _read_setting_with_aliases(rconn, ("thermal_guard_enabled",), "true")
                .strip()
                .lower()
                in ("true", "1", "yes")
            )
            try:
                thermal_max_cpu_gpu_c = max(
                    60,
                    min(
                        THERMAL_MAX_CPU_GPU_CEILING_C,
                        int(
                            float(
                                _read_setting_with_aliases(
                                    rconn,
                                    ("thermal_max_cpu_gpu_c",),
                                    str(THERMAL_DEFAULT_MAX_CPU_GPU_C),
                                ).strip()
                            )
                        ),
                    ),
                )
            except ValueError:
                thermal_max_cpu_gpu_c = THERMAL_DEFAULT_MAX_CPU_GPU_C
            try:
                thermal_max_nvme_c = max(
                    45,
                    min(
                        70,
                        int(
                            float(
                                _read_setting_with_aliases(
                                    rconn, ("thermal_max_nvme_c",), "58"
                                ).strip()
                            )
                        ),
                    ),
                )
            except ValueError:
                thermal_max_nvme_c = 58
            try:
                vlm_cooldown_seconds = round(
                    max(
                        0.0,
                        min(
                            30.0,
                            float(
                                _read_setting_with_aliases(
                                    rconn, ("vlm_cooldown_seconds",), "3.0"
                                ).strip()
                            ),
                        ),
                    ),
                    1,
                )
            except ValueError:
                vlm_cooldown_seconds = 3.0

            lane_rows = rconn.execute(
                "SELECT lane, state, concurrency_limit FROM pipeline_lanes ORDER BY lane_order ASC"
            ).fetchall()
            lane_concurrencies: dict[str, int] = {}
            lane_states: dict[str, str] = {}
            for r in lane_rows:
                lname = str(r["lane"])
                lane_concurrencies[lname] = max(1, int(r["concurrency_limit"]))
                lane_states[lname] = str(r["state"])

            # Support optional per-lane concurrency keys inside app_settings (e.g. lane_thumbs_concurrency)
            manual_overrides: set[str] = set()
            for lname in self.lanes:
                override_raw = _read_setting_with_aliases(
                    rconn, (f"lane_{lname}_concurrency",), ""
                ).strip()
                if override_raw:
                    with contextlib.suppress(ValueError):
                        lane_concurrencies[lname] = max(1, int(override_raw))
                        manual_overrides.add(lname)

        return WorkerRuntimeConfig(
            settings_version=version,
            llama_base_url=llama_base_url,
            vlm_backfill_policy=vlm_backfill_policy,
            vlm_pinned_model=vlm_pinned_model,
            vlm_allow_model_swap=vlm_allow_model_swap,
            vlm_yield_on_busy=vlm_yield_on_busy,
            vlm_missing_gps_fallback=vlm_missing_gps_fallback,
            proxy_cache_max_gib=proxy_cache_max_gib,
            face_cpu_threads=face_cpu_threads,
            performance_profile=performance_profile,
            pause_on_battery=pause_on_battery,
            offline_mode=offline_mode,
            thermal_guard_enabled=thermal_guard_enabled,
            thermal_max_cpu_gpu_c=thermal_max_cpu_gpu_c,
            thermal_max_nvme_c=thermal_max_nvme_c,
            vlm_cooldown_seconds=vlm_cooldown_seconds,
            lane_concurrencies=lane_concurrencies,
            lane_states=lane_states,
            manual_lane_overrides=frozenset(manual_overrides),
        )

    def _effective_cpu_count(self) -> int:
        if self._cpu_count_override is not None:
            return max(1, int(self._cpu_count_override))
        return max(1, int(os.cpu_count() or 4))

    def _read_cpu_lane_activity(self) -> dict[str, tuple[int, int]]:
        observed_lanes = (*ADAPTIVE_CPU_PEER_LANES, "vlm_local")
        placeholders = ",".join("?" for _ in observed_lanes)
        now_ms = current_time_ms()
        with self.db.read_conn() as rconn:
            rows = rconn.execute(
                f"""
                SELECT
                    lane,
                    COALESCE(SUM(CASE WHEN status = 'queued' AND run_after <= ? THEN 1 ELSE 0 END), 0) AS queued_cnt,
                    COALESCE(SUM(CASE WHEN status IN ('leased', 'running') THEN 1 ELSE 0 END), 0) AS active_cnt
                FROM jobs
                WHERE status IN ('queued', 'leased', 'running')
                  AND lane IN ({placeholders})
                GROUP BY lane
                """,
                (now_ms, *observed_lanes),
            ).fetchall()
        activity: dict[str, tuple[int, int]] = {lane: (0, 0) for lane in observed_lanes}
        for r in rows:
            activity[str(r["lane"])] = (int(r["queued_cnt"]), int(r["active_cnt"]))
        return activity

    def _update_face_context_tuning_locked(self) -> None:
        if self._context is None:
            return
        baseline_face = max(1, int(self._runtime_config.lane_concurrencies.get("face_cpu", 2)))
        effective_face = max(
            1, int(self._effective_lane_concurrencies.get("face_cpu", baseline_face))
        )
        threads_override, pool_size = compute_face_runtime_tuning(
            effective_face_slots=effective_face,
            baseline_face_slots=baseline_face,
            configured_face_threads=self._runtime_config.face_cpu_threads,
            cpu_count=self._effective_cpu_count(),
        )
        self._context.face_intra_op_threads_override = threads_override
        self._context.face_engine_pool_size = pool_size

    def _publish_effective_concurrency(
        self,
        lanes_snapshot: dict[str, tuple[int, int]],
        *,
        on_ac_power: bool,
    ) -> None:
        cpus = self._effective_cpu_count()
        budget = compute_adaptive_cpu_budget(cpus)
        try:
            with self.db.write_tx() as wconn:
                set_worker_effective_concurrency(
                    wconn,
                    lanes_snapshot,
                    pid=os.getpid(),
                    cpu_count=cpus,
                    cpu_budget=budget,
                    on_ac_power=on_ac_power,
                )
        except Exception as exc:
            logger.debug("Skipping worker_effective_concurrency publish: %s", exc)

    def _clear_effective_concurrency(self) -> None:
        try:
            with self.db.write_tx() as wconn:
                clear_worker_effective_concurrency(wconn)
        except Exception as exc:
            logger.debug("Skipping worker_effective_concurrency clear: %s", exc)

    def reconcile_adaptive_scaling_once(self, *, now: float | None = None) -> dict[str, int]:
        """Evaluate CPU lane activity & power state and reconcile adaptive worker pools with hysteresis."""
        ts = self._clock() if now is None else float(now)

        if not self.adaptive_scaling:
            with self._state_lock:
                baselines = {
                    lane: max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
                    for lane in self.lanes
                }
                if baselines != self._effective_lane_concurrencies:
                    self._effective_lane_concurrencies = baselines
                    self._update_face_context_tuning_locked()
                    if self._started:
                        self._reconcile_lane_workers_locked()
                return dict(self._effective_lane_concurrencies)

        activity = self._read_cpu_lane_activity()
        viewer_active = False
        try:
            with self.db.read_conn() as rconn:
                row = rconn.execute(
                    "SELECT value_json FROM app_settings WHERE key = 'viewer_active_until_ms'"
                ).fetchone()
                if row is not None and row["value_json"]:
                    viewer_active = int(row["value_json"]) > current_time_ms()
        except Exception:
            viewer_active = False
        publish_payload: dict[str, tuple[int, int]] | None = None
        on_ac_snapshot = True
        changed_lanes: dict[str, tuple[int, int]] = {}

        with self._state_lock:
            cfg = self._runtime_config
            on_ac_snapshot = not self._on_battery
            thermal_state_snapshot = self._thermal_state
            vlm_local_active = (
                cfg.lane_states.get("vlm_local", "running") == "running"
                and "vlm_local" not in self._battery_paused_lanes
                and "vlm_local" not in self._thermal_paused_lanes
                and sum(activity.get("vlm_local", (0, 0))) > 0
            )
            desired = compute_adaptive_lane_targets(
                lanes=self.lanes,
                baseline_concurrencies=cfg.lane_concurrencies,
                lane_states=cfg.lane_states,
                lane_activity=activity,
                on_ac_power=on_ac_snapshot,
                performance_profile=cfg.performance_profile,
                manual_overrides=cfg.manual_lane_overrides,
                battery_paused_lanes=self._battery_paused_lanes,
                thermal_paused_lanes=self._thermal_paused_lanes,
                thermal_state=thermal_state_snapshot,
                vlm_local_active=vlm_local_active,
                viewer_active=viewer_active,
                cpu_count=self._effective_cpu_count(),
            )

            busy_running_peers = {
                lane
                for lane in ADAPTIVE_CPU_PEER_LANES
                if cfg.lane_states.get(lane, "running") == "running"
                and lane not in self._battery_paused_lanes
                and lane not in self._thermal_paused_lanes
                and sum(activity.get(lane, (0, 0))) > 0
            }

            new_effective: dict[str, int] = {}
            for lane in self.lanes:
                baseline = max(1, int(cfg.lane_concurrencies.get(lane, 1)))
                cur = max(1, int(self._effective_lane_concurrencies.get(lane, baseline)))
                want = max(1, int(desired.get(lane, baseline)))

                if want == cur:
                    self._pending_scale_up_since.pop(lane, None)
                    self._pending_scale_down_since.pop(lane, None)
                    new_effective[lane] = cur
                elif want < cur:
                    self._pending_scale_up_since.pop(lane, None)
                    other_peer_busy = any(p != lane for p in busy_running_peers)
                    immediate = (
                        (not on_ac_snapshot)
                        or cfg.performance_profile.strip().lower() == "quiet"
                        or thermal_state_snapshot in ("warm", "throttled")
                        or vlm_local_active
                        or lane in cfg.manual_lane_overrides
                        or lane in self._battery_paused_lanes
                        or lane in self._thermal_paused_lanes
                        or cfg.lane_states.get(lane, "running") != "running"
                        or want < baseline
                        or other_peer_busy
                    )
                    if immediate:
                        new_effective[lane] = want
                        self._pending_scale_down_since.pop(lane, None)
                        if (
                            other_peer_busy
                            or (not on_ac_snapshot)
                            or thermal_state_snapshot in ("warm", "throttled")
                        ):
                            self._last_contention_scale_down_at[lane] = ts
                    else:
                        since = self._pending_scale_down_since.setdefault(lane, ts)
                        if (ts - since) >= self.adaptive_scale_down_hold_s:
                            new_effective[lane] = want
                            self._pending_scale_down_since.pop(lane, None)
                        else:
                            new_effective[lane] = cur
                else:
                    # want > cur: honor post-contention cooldown and scale-up stability delay
                    self._pending_scale_down_since.pop(lane, None)
                    last_down = self._last_contention_scale_down_at.get(lane)
                    if last_down is not None and (ts - last_down) < self.adaptive_cooldown_s:
                        self._pending_scale_up_since.pop(lane, None)
                        new_effective[lane] = cur
                    else:
                        since = self._pending_scale_up_since.setdefault(lane, ts)
                        if (ts - since) >= self.adaptive_scale_up_delay_s:
                            new_effective[lane] = want
                            self._pending_scale_up_since.pop(lane, None)
                        else:
                            new_effective[lane] = cur

            for lane in self.lanes:
                old_v = self._effective_lane_concurrencies.get(
                    lane, max(1, int(cfg.lane_concurrencies.get(lane, 1)))
                )
                if new_effective[lane] != old_v:
                    changed_lanes[lane] = (old_v, new_effective[lane])

            any_boosted = any(
                new_effective[lane] > max(1, int(cfg.lane_concurrencies.get(lane, 1)))
                for lane in self.lanes
            )

            if changed_lanes:
                self._effective_lane_concurrencies = new_effective
                self._update_face_context_tuning_locked()
                if self._started:
                    self._reconcile_lane_workers_locked()
                self._last_effective_publish_at = ts
                publish_payload = {
                    lane: (
                        new_effective[lane],
                        max(1, int(cfg.lane_concurrencies.get(lane, 1))),
                    )
                    for lane in self.lanes
                }
            elif any_boosted and (
                self._last_effective_publish_at is None
                or (ts - self._last_effective_publish_at) >= _ADAPTIVE_PUBLISH_HEARTBEAT_S
            ):
                self._last_effective_publish_at = ts
                publish_payload = {
                    lane: (
                        new_effective[lane],
                        max(1, int(cfg.lane_concurrencies.get(lane, 1))),
                    )
                    for lane in self.lanes
                }

            result = dict(self._effective_lane_concurrencies)

        if changed_lanes:
            logger.info(
                "Adaptive CPU scaling adjusted lanes (on_ac=%s, cpus=%d, budget=%d): %s",
                on_ac_snapshot,
                self._effective_cpu_count(),
                compute_adaptive_cpu_budget(self._effective_cpu_count()),
                {k: f"{old}->{new}" for k, (old, new) in changed_lanes.items()},
            )

        if publish_payload is not None:
            self._publish_effective_concurrency(publish_payload, on_ac_power=on_ac_snapshot)

        return result

    def reload_settings_if_changed(self, *, force: bool = False) -> bool:
        """Poll `settings_version` and lane limits; live-update worker config & thread pools if changed."""
        new_cfg = self._load_runtime_config()
        publish_payload: dict[str, tuple[int, int]] | None = None
        thermal_status_to_publish: ThermalStatusOut | None = None
        on_ac_snapshot = True
        with self._state_lock:
            changed = force or (new_cfg != self._runtime_config)
            if not changed:
                return False
            old_cfg = self._runtime_config
            old_version = old_cfg.settings_version
            self._runtime_config = new_cfg
            on_ac_snapshot = not self._on_battery
            quiet_mode = new_cfg.performance_profile.strip().lower() == "quiet"

            if not new_cfg.thermal_guard_enabled and (
                self._thermal_state != "normal"
                or self._thermal_paused_lanes
                or self._thermal_compute_hot_streak > 0
            ):
                to_resume = sorted(self._thermal_paused_lanes - self._battery_paused_lanes)
                still_battery = sorted(self._thermal_paused_lanes & self._battery_paused_lanes)
                if to_resume or still_battery:
                    with self.db.write_tx() as wconn:
                        for lane in to_resume:
                            resume_lane_for_reason(wconn, lane)
                        for lane in still_battery:
                            set_lane_pause_reason(wconn, lane, "battery")
                    updated_states = dict(new_cfg.lane_states)
                    for lane in to_resume:
                        if updated_states.get(lane) == "paused_user":
                            updated_states[lane] = "running"
                    self._runtime_config = WorkerRuntimeConfig(
                        settings_version=new_cfg.settings_version,
                        llama_base_url=new_cfg.llama_base_url,
                        vlm_backfill_policy=new_cfg.vlm_backfill_policy,
                        vlm_pinned_model=new_cfg.vlm_pinned_model,
                        vlm_allow_model_swap=new_cfg.vlm_allow_model_swap,
                        vlm_yield_on_busy=new_cfg.vlm_yield_on_busy,
                        vlm_missing_gps_fallback=new_cfg.vlm_missing_gps_fallback,
                        proxy_cache_max_gib=new_cfg.proxy_cache_max_gib,
                        face_cpu_threads=new_cfg.face_cpu_threads,
                        performance_profile=new_cfg.performance_profile,
                        pause_on_battery=new_cfg.pause_on_battery,
                        offline_mode=new_cfg.offline_mode,
                        thermal_guard_enabled=new_cfg.thermal_guard_enabled,
                        thermal_max_cpu_gpu_c=new_cfg.thermal_max_cpu_gpu_c,
                        thermal_max_nvme_c=new_cfg.thermal_max_nvme_c,
                        vlm_cooldown_seconds=new_cfg.vlm_cooldown_seconds,
                        lane_concurrencies=new_cfg.lane_concurrencies,
                        lane_states=updated_states,
                        manual_lane_overrides=new_cfg.manual_lane_overrides,
                    )
                    new_cfg = self._runtime_config
                self._thermal_paused_lanes.clear()
                self._thermal_compute_hot_streak = 0
                self._thermal_state = "normal"
                self._thermal_reason = None
                thermal_status_to_publish = self._build_thermal_status_locked(
                    self.last_thermal_snapshot
                )
                self.last_thermal_status = thermal_status_to_publish
            elif new_cfg.thermal_guard_enabled and (
                new_cfg.thermal_guard_enabled != old_cfg.thermal_guard_enabled
                or new_cfg.thermal_max_cpu_gpu_c != old_cfg.thermal_max_cpu_gpu_c
                or new_cfg.thermal_max_nvme_c != old_cfg.thermal_max_nvme_c
                or new_cfg.vlm_cooldown_seconds != old_cfg.vlm_cooldown_seconds
            ):
                limits_raised = (
                    new_cfg.thermal_max_cpu_gpu_c > old_cfg.thermal_max_cpu_gpu_c
                    or new_cfg.thermal_max_nvme_c > old_cfg.thermal_max_nvme_c
                )
                if (
                    self._thermal_state == "throttled"
                    and limits_raised
                    and self.last_thermal_snapshot is not None
                ):
                    reeval_state, reeval_reason = evaluate_thermal_state(
                        self.last_thermal_snapshot,
                        previous_state="normal",
                        guard_enabled=True,
                        max_cpu_gpu_c=new_cfg.thermal_max_cpu_gpu_c,
                        max_nvme_c=new_cfg.thermal_max_nvme_c,
                    )
                    self._thermal_state = reeval_state
                    self._thermal_reason = reeval_reason
                    if reeval_state != "throttled":
                        self._thermal_compute_hot_streak = 0
                        to_resume = sorted(
                            self._thermal_paused_lanes - self._battery_paused_lanes
                        )
                        still_battery = sorted(
                            self._thermal_paused_lanes & self._battery_paused_lanes
                        )
                        if to_resume or still_battery:
                            with self.db.write_tx() as wconn:
                                for lane in to_resume:
                                    resume_lane_for_reason(wconn, lane)
                                for lane in still_battery:
                                    set_lane_pause_reason(wconn, lane, "battery")
                            updated_states = dict(new_cfg.lane_states)
                            for lane in to_resume:
                                if updated_states.get(lane) == "paused_user":
                                    updated_states[lane] = "running"
                            self._runtime_config = WorkerRuntimeConfig(
                                settings_version=new_cfg.settings_version,
                                llama_base_url=new_cfg.llama_base_url,
                                vlm_backfill_policy=new_cfg.vlm_backfill_policy,
                                vlm_pinned_model=new_cfg.vlm_pinned_model,
                                vlm_allow_model_swap=new_cfg.vlm_allow_model_swap,
                                vlm_yield_on_busy=new_cfg.vlm_yield_on_busy,
                                vlm_missing_gps_fallback=new_cfg.vlm_missing_gps_fallback,
                                proxy_cache_max_gib=new_cfg.proxy_cache_max_gib,
                                face_cpu_threads=new_cfg.face_cpu_threads,
                                performance_profile=new_cfg.performance_profile,
                                pause_on_battery=new_cfg.pause_on_battery,
                                offline_mode=new_cfg.offline_mode,
                                thermal_guard_enabled=new_cfg.thermal_guard_enabled,
                                thermal_max_cpu_gpu_c=new_cfg.thermal_max_cpu_gpu_c,
                                thermal_max_nvme_c=new_cfg.thermal_max_nvme_c,
                                vlm_cooldown_seconds=new_cfg.vlm_cooldown_seconds,
                                lane_concurrencies=new_cfg.lane_concurrencies,
                                lane_states=updated_states,
                                manual_lane_overrides=new_cfg.manual_lane_overrides,
                            )
                            new_cfg = self._runtime_config
                        self._thermal_paused_lanes.clear()
                if self.last_thermal_status is not None or self.last_thermal_snapshot is not None:
                    thermal_status_to_publish = self._build_thermal_status_locked(
                        self.last_thermal_snapshot
                    )
                    self.last_thermal_status = thermal_status_to_publish

            effective_changed = False
            for lane in self.lanes:
                old_base = max(1, int(old_cfg.lane_concurrencies.get(lane, 1)))
                new_base = max(1, int(new_cfg.lane_concurrencies.get(lane, 1)))
                cur_eff = self._effective_lane_concurrencies.get(lane, old_base)
                must_reset = (
                    (not self.adaptive_scaling)
                    or quiet_mode
                    or old_base != new_base
                    or lane in new_cfg.manual_lane_overrides
                    or new_cfg.lane_states.get(lane, "running") != "running"
                )
                if must_reset or cur_eff < new_base:
                    if cur_eff != new_base:
                        effective_changed = True
                    self._effective_lane_concurrencies[lane] = new_base
                    self._pending_scale_up_since.pop(lane, None)
                    self._pending_scale_down_since.pop(lane, None)

            self._update_face_context_tuning_locked()
            if self._started:
                self._reconcile_lane_workers_locked()
            if effective_changed:
                self._last_effective_publish_at = self._clock()
                publish_payload = {
                    lane: (
                        self._effective_lane_concurrencies[lane],
                        max(1, int(new_cfg.lane_concurrencies.get(lane, 1))),
                    )
                    for lane in self.lanes
                }

        if publish_payload is not None:
            self._publish_effective_concurrency(publish_payload, on_ac_power=on_ac_snapshot)
        if thermal_status_to_publish is not None:
            self._publish_thermal_status(thermal_status_to_publish)

        logger.info(
            "Worker hot-reloaded settings (v%d -> v%d, llama_base_url=%s, lanes=%s)",
            old_version,
            new_cfg.settings_version,
            new_cfg.llama_base_url,
            {k: new_cfg.lane_concurrencies.get(k, 1) for k in self.lanes},
        )
        return True

    def _reconcile_lane_workers_locked(self) -> None:
        """Adjust running worker threads per lane to match effective lane concurrencies."""
        for lane in self.lanes:
            baseline = max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
            target = max(1, int(self._effective_lane_concurrencies.get(lane, baseline)))
            slots = self._lane_slots.setdefault(lane, [])
            # Drop any dead threads first
            slots[:] = [s for s in slots if s.thread.is_alive() or not s.stop_event.is_set()]

            while len(slots) < target:
                self._slot_counter += 1
                slot = _LaneWorkerSlot(lane, self._slot_counter, self)
                slots.append(slot)
                slot.start()

            while len(slots) > target:
                excess = slots.pop()
                excess.request_stop()

    def _reap_once(self) -> int:
        with self.db.write_tx() as wconn:
            reaped = reap_stale_leases(wconn)
            cloud_reaped = reap_expired_cloud_approvals(wconn)
        if reaped > 0:
            logger.info("Reaped %d stale job leases", reaped)
        if cloud_reaped["expired_approvals"] > 0 or cloud_reaped["cancelled_jobs"] > 0:
            logger.info(
                "Reaped %d expired cloud approval(s) and cancelled %d stale cloud_optin job(s)",
                cloud_reaped["expired_approvals"],
                cloud_reaped["cancelled_jobs"],
            )
        return reaped

    def _heartbeat_loop(self) -> None:
        while not self.stop_event.wait(self.heartbeat_interval_s):
            with self._leases_lock:
                snapshot = list(self._active_leases.values())
            if not snapshot:
                continue
            try:
                with self.db.write_tx() as wconn:
                    for lease in snapshot:
                        heartbeat_job(
                            wconn,
                            job_id=lease.job_id,
                            worker_id=lease.worker_id,
                            lease_ttl_ms=lease.lease_ttl_ms,
                        )
            except Exception as exc:
                logger.warning("Lease heartbeat tick failed: %s", exc)

    def _control_loop(self) -> None:
        now_init = time.monotonic()
        last_reap = now_init
        last_health = 0.0
        last_thermal = 0.0
        last_maint = now_init
        last_watch_sync = now_init
        last_periodic_scan = now_init
        while not self.stop_event.wait(self.settings_poll_s):
            settings_changed = False
            try:
                settings_changed = self.reload_settings_if_changed()
            except Exception as exc:
                logger.warning("Settings hot-reload check failed: %s", exc)

            now = time.monotonic()
            if self._watcher is not None and (
                settings_changed or (now - last_watch_sync >= self.library_sync_interval_s)
            ):
                last_watch_sync = now
                try:
                    self.sync_watchers_once()
                except Exception as exc:
                    logger.warning("LibraryWatcher sync_libraries failed: %s", exc)

            if self._watcher is not None and (
                now - last_periodic_scan >= self.periodic_scan_interval_s
            ):
                last_periodic_scan = now
                try:
                    self.poll_degraded_or_network_libraries_once()
                except Exception as exc:
                    logger.warning("Periodic degraded/NAS library poll failed: %s", exc)

            if now - last_health >= self.health_poll_s:
                last_health = now
                try:
                    self.check_system_health_once()
                except Exception as exc:
                    logger.warning("System health / battery governance check failed: %s", exc)

            if now - last_thermal >= self.thermal_poll_s:
                last_thermal = now
                try:
                    self.check_thermals_once()
                except Exception as exc:
                    logger.warning("Thermal governance check failed: %s", exc)

            if self.adaptive_scaling:
                try:
                    self.reconcile_adaptive_scaling_once()
                except Exception as exc:
                    logger.warning("Adaptive CPU scaling reconcile failed: %s", exc)

            if now - last_reap >= self.reaper_interval_s:
                last_reap = now
                try:
                    self._reap_once()
                except Exception as exc:
                    logger.warning("Stale lease reaper failed: %s", exc)

            # Evict idle CPU model caches if no job ran for idle_model_evict_s
            if self.idle_model_evict_s > 0.0:
                clock_now = self._clock()
                with self._leases_lock:
                    no_leases = not self._active_leases
                if (
                    no_leases
                    and self._last_model_evict_at < self._last_job_activity_at
                    and (clock_now - self._last_job_activity_at) >= self.idle_model_evict_s
                ):
                    try:
                        self.evict_idle_model_caches()
                    except Exception as exc:
                        logger.debug("Idle model-cache eviction tick failed: %s", exc)

            if now - last_maint >= self.idle_maintenance_interval_s:
                last_maint = now
                try:
                    self.run_idle_maintenance_if_idle()
                except Exception as exc:
                    logger.warning("Idle maintenance tick failed: %s", exc)

    def start(self) -> None:
        """Start worker lanes, heartbeat thread, control/hot-reload thread, and optional watchers."""
        with self._state_lock:
            if self._started:
                return
            if self.apply_nice:
                _apply_best_effort_nice(10)

            self.config.ensure_directories()
            self.stop_event.clear()
            self._reap_once()

            # Crash-safe recovery: automatically resume any lanes left paused by a prior crash/reboot
            # during thermal or battery throttling (never touching user-paused lanes).
            with self.db.write_tx() as wconn:
                recovered_lanes = resume_transient_paused_lanes(wconn)
            if recovered_lanes:
                logger.info(
                    "Recovered transient thermal/battery-paused lanes on startup: %s",
                    ", ".join(recovered_lanes),
                )

            if "ingest_fast" in self.lanes:
                self._exiftool_pool = ExifToolPool(pool_size=self._exiftool_pool_size)

            self._context = JobExecutionContext(
                db=self.db,
                config=self.config,
                exiftool_pool=self._exiftool_pool,
                http_client=self._http_client,
                geonames_db_path=self._geonames_db_path,
                embedder=self._embedder,
                visual_image_embedder=self._visual_image_embedder,
                visual_text_embedder=self._visual_text_embedder,
                ocr_engine=self._ocr_engine,
                video_transcriber=self._video_transcriber,
                face_engine=self._face_engine,
                cloud_transport=self._cloud_transport,
            )

            self._runtime_config = self._load_runtime_config()
            self._effective_lane_concurrencies = {
                lane: max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
                for lane in self.lanes
            }
            self._pending_scale_up_since.clear()
            self._pending_scale_down_since.clear()
            self._last_contention_scale_down_at.clear()
            self._last_effective_publish_at = None
            self._update_face_context_tuning_locked()
            self._started = True
            self._reconcile_lane_workers_locked()

            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop,
                name="mirrormere-heartbeat",
                daemon=True,
            )
            self._heartbeat_thread.start()

            self._control_thread = threading.Thread(
                target=self._control_loop,
                name="mirrormere-control",
                daemon=True,
            )
            self._control_thread.start()

            if self.enable_watchers:
                watcher_kwargs: dict[str, Any] = {}
                if self._watcher_proc_inotify_path is not None:
                    watcher_kwargs["proc_inotify_path"] = self._watcher_proc_inotify_path
                if self._watcher_proc_mounts_path is not None:
                    watcher_kwargs["proc_mounts_path"] = self._watcher_proc_mounts_path
                self._watcher = LibraryWatcher(self.db, **watcher_kwargs)
                self._watcher.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Gracefully stop all worker lanes, background threads, watchers, and exiftool daemons."""
        with self._state_lock:
            if not self._started:
                return
            self._started = False
            self.stop_event.set()
            all_slots = [s for slots in self._lane_slots.values() for s in slots]
            for s in all_slots:
                s.request_stop()
            for slots in self._lane_slots.values():
                slots.clear()

        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

        deadline = time.monotonic() + timeout
        for slot in all_slots:
            rem = max(0.1, deadline - time.monotonic())
            slot.join(timeout=rem)

        if self._control_thread is not None:
            self._control_thread.join(timeout=max(0.2, deadline - time.monotonic()))
            self._control_thread = None

        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=max(0.2, deadline - time.monotonic()))
            self._heartbeat_thread = None

        if self._exiftool_pool is not None:
            self._exiftool_pool.close()
            self._exiftool_pool = None

        with self._state_lock:
            to_resume = sorted(self._thermal_paused_lanes | self._battery_paused_lanes)
            self._thermal_paused_lanes.clear()
            self._battery_paused_lanes.clear()
            self._thermal_compute_hot_streak = 0
            self._thermal_state = "normal"
            self._thermal_reason = None
        if to_resume:
            try:
                with self.db.write_tx() as wconn:
                    for lane in to_resume:
                        resume_lane_for_reason(wconn, lane)
            except Exception as exc:
                logger.debug("Skipping transient-paused lane resume on stop: %s", exc)

        self._clear_effective_concurrency()
        self._clear_thermal_status()

    def run_forever(self) -> None:
        """Start supervisor and block until SIGINT/SIGTERM."""
        prev_handlers: dict[int, Any] = {}

        def _handle_signal(_signum: int, _frame: Any) -> None:
            self.stop_event.set()

        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    prev_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _handle_signal)
                except (ValueError, OSError):
                    pass

        self.start()
        try:
            while not self.stop_event.is_set():
                self.stop_event.wait(0.5)
        finally:
            self.stop()
            for sig, handler in prev_handlers.items():
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, handler)
