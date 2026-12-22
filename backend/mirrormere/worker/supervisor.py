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
    current_time_ms,
    heartbeat_job,
    reap_expired_cloud_approvals,
    reap_stale_leases,
    set_worker_effective_concurrency,
)
from mirrormere.db.queries.settings import get_settings_version
from mirrormere.models import SystemHealthOut
from mirrormere.ops.backup import get_system_health, run_idle_maintenance
from mirrormere.worker.handlers.cloud_gemini import CloudTransport
from mirrormere.worker.handlers.faces import FaceEngine
from mirrormere.worker.handlers.metadata import ExifToolPool
from mirrormere.worker.handlers.scanner import LibraryWatcher
from mirrormere.worker.handlers.vlm_local import (
    DEFAULT_LLAMA_BASE_URL,
    _read_setting_with_aliases,
)
from mirrormere.worker.queue import JobExecutionContext, process_one_job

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
    cpu_count: int | None = None,
) -> dict[str, int]:
    """Compute effective per-lane concurrency targets redistributing idle CPU headroom.

    - Never boosts on battery, in `quiet` performance profile, or for manually overridden /
      non-running lanes.
    - Never drops a lane below its configured baseline concurrency.
    - Never boosts a lane above its active + queued work demand or CPU-scaled cap.
    """
    targets: dict[str, int] = {
        lane: max(1, int(baseline_concurrencies.get(lane, 1))) for lane in lanes
    }
    if not on_ac_power or performance_profile.strip().lower() == "quiet":
        return targets

    budget = compute_adaptive_cpu_budget(cpu_count)
    caps = compute_adaptive_lane_caps(cpu_count)

    busy_cpu_lanes: list[str] = []
    for lane in ADAPTIVE_CPU_PEER_LANES:
        if lane_states.get(lane, "running") != "running":
            continue
        if lane in battery_paused_lanes:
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
            if sup.is_lane_battery_paused(self.lane):
                self.stop_event.wait(min(1.0, sup.poll_interval_s * 4))
                continue

            try:
                res = process_one_job(
                    sup.context,
                    lane=self.lane,
                    worker_id=self.worker_id,
                    on_lease_start=sup._register_lease,
                    on_lease_end=sup._unregister_lease,
                )
            except Exception as exc:
                logger.exception("Unhandled error in lane %s worker loop: %s", self.lane, exc)
                res = None

            if res is None:
                self.stop_event.wait(sup.poll_interval_s)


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
        idle_maintenance_interval_s: float = 3600.0,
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
        self.idle_maintenance_interval_s = idle_maintenance_interval_s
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
        self.last_system_health: SystemHealthOut | None = None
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
                        row = wconn.execute(
                            "SELECT state FROM pipeline_lanes WHERE lane = ?",
                            (lane,),
                        ).fetchone()
                        if row is not None and str(row["state"]) == "running":
                            wconn.execute(
                                """
                                UPDATE pipeline_lanes
                                SET state = 'paused_user',
                                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                                WHERE lane = ? AND state = 'running'
                                """,
                                (lane,),
                            )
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
                to_resume = sorted(self._battery_paused_lanes)
                with self.db.write_tx() as wconn:
                    for lane in to_resume:
                        wconn.execute(
                            """
                            UPDATE pipeline_lanes
                            SET state = 'running',
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                            WHERE lane = ? AND state = 'paused_user'
                            """,
                            (lane,),
                        )
                self._battery_paused_lanes.clear()
                lanes_mutated = True
                logger.info(
                    "AC power restored or pause_on_battery disabled; auto-resumed lanes: %s",
                    ", ".join(to_resume),
                )

        if lanes_mutated:
            self.reload_settings_if_changed()

        if self.adaptive_scaling and (
            lanes_mutated or self._on_battery or self._on_battery != prev_on_battery
        ):
            self.reconcile_adaptive_scaling_once()

        if health.warnings:
            logger.debug("System health warnings: %s", "; ".join(health.warnings))
        return health

    def run_idle_maintenance_if_idle(self) -> dict[str, Any] | None:
        """Run SQLite PRAGMA optimize + incremental_vacuum when no jobs are actively leased/running."""
        with self._leases_lock:
            if self._active_leases:
                return None
        with self.db.read_conn() as rconn:
            row = rconn.execute(
                "SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ('leased', 'running')"
            ).fetchone()
            if row is not None and int(row["cnt"]) > 0:
                return None
        result = run_idle_maintenance(self.db)
        logger.info("Completed idle DB maintenance: %s", result)
        return result

    def _register_lease(self, job_id: int, worker_id: str, lease_ttl_ms: int) -> None:
        with self._leases_lock:
            self._active_leases[job_id] = _ActiveLease(
                job_id=job_id,
                worker_id=worker_id,
                lease_ttl_ms=lease_ttl_ms,
            )

    def _unregister_lease(self, job_id: int) -> None:
        with self._leases_lock:
            self._active_leases.pop(job_id, None)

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
            lane_concurrencies=lane_concurrencies,
            lane_states=lane_states,
            manual_lane_overrides=frozenset(manual_overrides),
        )

    def _effective_cpu_count(self) -> int:
        if self._cpu_count_override is not None:
            return max(1, int(self._cpu_count_override))
        return max(1, int(os.cpu_count() or 4))

    def _read_cpu_lane_activity(self) -> dict[str, tuple[int, int]]:
        placeholders = ",".join("?" for _ in ADAPTIVE_CPU_PEER_LANES)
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
                (now_ms, *ADAPTIVE_CPU_PEER_LANES),
            ).fetchall()
        activity: dict[str, tuple[int, int]] = {lane: (0, 0) for lane in ADAPTIVE_CPU_PEER_LANES}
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
        publish_payload: dict[str, tuple[int, int]] | None = None
        on_ac_snapshot = True
        changed_lanes: dict[str, tuple[int, int]] = {}

        with self._state_lock:
            cfg = self._runtime_config
            on_ac_snapshot = not self._on_battery
            desired = compute_adaptive_lane_targets(
                lanes=self.lanes,
                baseline_concurrencies=cfg.lane_concurrencies,
                lane_states=cfg.lane_states,
                lane_activity=activity,
                on_ac_power=on_ac_snapshot,
                performance_profile=cfg.performance_profile,
                manual_overrides=cfg.manual_lane_overrides,
                battery_paused_lanes=self._battery_paused_lanes,
                cpu_count=self._effective_cpu_count(),
            )

            busy_running_peers = {
                lane
                for lane in ADAPTIVE_CPU_PEER_LANES
                if cfg.lane_states.get(lane, "running") == "running"
                and lane not in self._battery_paused_lanes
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
                        or lane in cfg.manual_lane_overrides
                        or lane in self._battery_paused_lanes
                        or cfg.lane_states.get(lane, "running") != "running"
                        or want < baseline
                        or other_peer_busy
                    )
                    if immediate:
                        new_effective[lane] = want
                        self._pending_scale_down_since.pop(lane, None)
                        if other_peer_busy or (not on_ac_snapshot):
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
        last_maint = now_init
        while not self.stop_event.wait(self.settings_poll_s):
            try:
                self.reload_settings_if_changed()
            except Exception as exc:
                logger.warning("Settings hot-reload check failed: %s", exc)

            now = time.monotonic()
            if now - last_health >= self.health_poll_s:
                last_health = now
                try:
                    self.check_system_health_once()
                except Exception as exc:
                    logger.warning("System health / battery governance check failed: %s", exc)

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
                self._watcher = LibraryWatcher(self.db)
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

        self._clear_effective_concurrency()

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
