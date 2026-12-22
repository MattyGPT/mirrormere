"""Multi-lane threaded worker supervisor with ~1s settings_version hot-reload, heartbeats, reaper, and clean shutdown."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import (
    heartbeat_job,
    reap_expired_cloud_approvals,
    reap_stale_leases,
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

    def is_lane_battery_paused(self, lane: str) -> bool:
        with self._state_lock:
            return lane in self._battery_paused_lanes

    def check_system_health_once(self) -> SystemHealthOut:
        """Poll AC/battery health, pause heavy lanes on battery, and auto-resume only battery-paused lanes on AC."""
        self.reload_settings_if_changed()
        health = self._health_provider()
        with self._state_lock:
            self.last_system_health = health
            pause_on_battery = self._runtime_config.pause_on_battery
            should_pause = pause_on_battery and (not health.on_ac_power)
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
                logger.info(
                    "AC power restored or pause_on_battery disabled; auto-resumed lanes: %s",
                    ", ".join(to_resume),
                )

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
            for lname in self.lanes:
                override_raw = _read_setting_with_aliases(
                    rconn, (f"lane_{lname}_concurrency",), ""
                ).strip()
                if override_raw:
                    with contextlib.suppress(ValueError):
                        lane_concurrencies[lname] = max(1, int(override_raw))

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
        )

    def reload_settings_if_changed(self, *, force: bool = False) -> bool:
        """Poll `settings_version` and lane limits; live-update worker config & thread pools if changed."""
        new_cfg = self._load_runtime_config()
        with self._state_lock:
            changed = force or (new_cfg != self._runtime_config)
            if not changed:
                return False
            old_version = self._runtime_config.settings_version
            self._runtime_config = new_cfg
            if self._started:
                self._reconcile_lane_workers_locked()

        logger.info(
            "Worker hot-reloaded settings (v%d -> v%d, llama_base_url=%s, lanes=%s)",
            old_version,
            new_cfg.settings_version,
            new_cfg.llama_base_url,
            {k: new_cfg.lane_concurrencies.get(k, 1) for k in self.lanes},
        )
        return True

    def _reconcile_lane_workers_locked(self) -> None:
        """Adjust running worker threads per lane to match `runtime_config.lane_concurrencies`."""
        for lane in self.lanes:
            target = max(1, int(self._runtime_config.lane_concurrencies.get(lane, 1)))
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
