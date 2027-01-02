"""Six-lane atomic job queue, leasing, single-flight circuit-breaker canary, and lane control."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from mirrormere.db.queries.settings import get_setting, is_offline_mode
from mirrormere.models import (
    DeadLetterJobOut,
    LaneState,
    LlamaStatusOut,
    PipelineCounts,
    PipelineStatus,
    ThermalStatusOut,
)

NO_RETRY_BURN_CODES = frozenset({"LLAMA_OFFLINE", "LLAMA_BUSY", "LLAMA_MODEL_MISMATCH"})
CIRCUIT_TRIP_CODES = frozenset({"LLAMA_OFFLINE", "LLAMA_MODEL_MISMATCH"})

WORKER_EFFECTIVE_CONCURRENCY_KEY = "worker_effective_concurrency"
WORKER_EFFECTIVE_CONCURRENCY_TTL_MS = 60_000
WORKER_THERMAL_STATUS_KEY = "worker_thermal_status"
WORKER_THERMAL_STATUS_TTL_MS = 60_000
GPU_WORKER_STATUS_KEY = "gpu_worker_status"
GPU_WORKER_HEARTBEAT_TTL_MS = 45_000
GPU_WORKER_YIELD_MAX_WAIT_SEC = 90
GPU_ACCELERATED_JOB_TYPES: tuple[str, ...] = ("raw_ai_denoise", "batch_export_asset")

_CLOUD_COVERED_VLM_CACHE_LOCK = threading.Lock()
_CLOUD_COVERED_VLM_CACHE: dict[tuple[str, int, int, int], tuple[float, int]] = {}
_CLOUD_COVERED_VLM_CACHE_TTL_SEC = 4.0
_CLOUD_COVERED_VLM_CACHE_MAX_ENTRIES = 64
_CLOUD_COVERED_VLM_CACHE_MIN_ROWS = 250


def _db_cache_identity(conn: sqlite3.Connection) -> str:
    """Return a stable per-database identifier for short-lived in-memory query caches."""
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            name = row["name"] if isinstance(row, sqlite3.Row) else row[1]
            if str(name) == "main":
                file_path = str(row["file"] if isinstance(row, sqlite3.Row) else row[2])
                if file_path:
                    return file_path
                break
    except sqlite3.Error:
        pass
    return f":memory:{id(conn)}"


def _count_cloud_covered_vlm_queued(
    conn: sqlite3.Connection,
    *,
    vlm_local_queued: int,
    cloud_optin_queued: int,
    cloud_optin_active: int,
) -> int:
    """Count queued `vlm_local` `vlm_tag` jobs already covered by runnable/active `cloud_vlm_tag`.

    Guarded by caller counts (0 ms when either side is empty). Uses `idx_jobs_dequeue`,
    `idx_ai_approvals_status`, and `idx_jobs_lease_expiry` (with unary `+asset_id` so SQLite
    never falls back to scanning `idx_jobs_asset`) plus a bounded 4s TTL cache keyed on
    `(db_id, vlm_local_queued, cloud_optin_queued, cloud_optin_active)` for large queues.
    """
    if vlm_local_queued <= 0 or (cloud_optin_queued + cloud_optin_active) <= 0:
        return 0

    use_cache = (
        vlm_local_queued + cloud_optin_queued + cloud_optin_active
        >= _CLOUD_COVERED_VLM_CACHE_MIN_ROWS
    )
    cache_key: tuple[str, int, int, int] | None = None
    now_mono = 0.0
    if use_cache:
        cache_key = (
            _db_cache_identity(conn),
            vlm_local_queued,
            cloud_optin_queued,
            cloud_optin_active,
        )
        now_mono = time.monotonic()
        with _CLOUD_COVERED_VLM_CACHE_LOCK:
            cached = _CLOUD_COVERED_VLM_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < _CLOUD_COVERED_VLM_CACHE_TTL_SEC:
                return min(cached[1], vlm_local_queued)

    subqueries: list[str] = []
    if cloud_optin_queued > 0:
        subqueries.append(
            """
            SELECT asset_id FROM jobs
            WHERE lane = 'cloud_optin'
              AND status = 'queued'
              AND job_type = 'cloud_vlm_tag'
              AND +asset_id IS NOT NULL
              AND approval_id IN (
                  SELECT id FROM ai_approvals
                  WHERE status = 'approved'
                    AND (expires_at IS NULL OR expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
              )
            """
        )
    if cloud_optin_active > 0:
        subqueries.append(
            """
            SELECT asset_id FROM jobs
            WHERE status IN ('leased', 'running')
              AND lane = 'cloud_optin'
              AND job_type = 'cloud_vlm_tag'
              AND +asset_id IS NOT NULL
            """
        )

    cloud_union_sql = "\nUNION ALL\n".join(subqueries)
    row = conn.execute(
        f"""
        SELECT COUNT(*)
        FROM jobs v
        WHERE v.lane = 'vlm_local'
          AND v.status = 'queued'
          AND v.job_type = 'vlm_tag'
          AND +v.asset_id IS NOT NULL
          AND v.asset_id IN (
              {cloud_union_sql}
          )
        """
    ).fetchone()
    covered = min(int(row[0]) if row is not None else 0, vlm_local_queued)

    if use_cache and cache_key is not None:
        with _CLOUD_COVERED_VLM_CACHE_LOCK:
            if len(_CLOUD_COVERED_VLM_CACHE) >= _CLOUD_COVERED_VLM_CACHE_MAX_ENTRIES:
                expired_keys = [
                    k
                    for k, (ts, _) in _CLOUD_COVERED_VLM_CACHE.items()
                    if (now_mono - ts) >= _CLOUD_COVERED_VLM_CACHE_TTL_SEC
                ]
                for k in expired_keys:
                    _CLOUD_COVERED_VLM_CACHE.pop(k, None)
                if len(_CLOUD_COVERED_VLM_CACHE) >= _CLOUD_COVERED_VLM_CACHE_MAX_ENTRIES:
                    oldest_key = min(
                        _CLOUD_COVERED_VLM_CACHE.items(), key=lambda kv: kv[1][0]
                    )[0]
                    _CLOUD_COVERED_VLM_CACHE.pop(oldest_key, None)
            _CLOUD_COVERED_VLM_CACHE[cache_key] = (now_mono, covered)

    return covered


def current_time_ms() -> int:
    """Return current Unix epoch time in milliseconds."""
    return int(time.time() * 1000)


def enqueue_job(
    conn: sqlite3.Connection,
    *,
    lane: str,
    job_type: str,
    dedupe_key: str,
    priority: int = 100,
    asset_id: int | None = None,
    approval_id: int | None = None,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 5,
    run_after_ms: int = 0,
) -> tuple[int, bool]:
    """Idempotently enqueue a job; returns (job_id, created). Enforces DB cloud CHECK guardrail."""
    existing = conn.execute(
        """
        SELECT id, status, priority, run_after FROM jobs
        WHERE dedupe_key = ?
          AND status IN ('queued', 'leased', 'running', 'paused')
        LIMIT 1
        """,
        (dedupe_key,),
    ).fetchone()
    if existing is not None:
        existing_id = int(existing["id"])
        if str(existing["status"]) == "queued" and (
            int(priority) < int(existing["priority"])
            or int(run_after_ms) < int(existing["run_after"])
        ):
            conn.execute(
                """
                UPDATE jobs
                SET priority = MIN(priority, ?),
                    run_after = MIN(run_after, ?),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                  AND status = 'queued'
                """,
                (int(priority), int(run_after_ms), existing_id),
            )
        return existing_id, False

    payload_json = json.dumps(payload or {}, separators=(",", ":"))
    cur = conn.execute(
        """
        INSERT INTO jobs (
            lane, job_type, priority, asset_id, approval_id,
            dedupe_key, payload_json, status, max_attempts, run_after
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
        RETURNING id
        """,
        (
            lane,
            job_type,
            priority,
            asset_id,
            approval_id,
            dedupe_key,
            payload_json,
            max_attempts,
            run_after_ms,
        ),
    )
    return int(cur.fetchone()["id"]), True


_BULK_JOB_CHUNK_SIZE = 450


def enqueue_text_embed_jobs(
    conn: sqlite3.Connection,
    asset_ids: Iterable[int],
    *,
    lane: str = "ingest_fast",
    priority: int = 80,
    max_attempts: int = 5,
    run_after_ms: int = 0,
) -> list[int]:
    """Idempotently bulk-enqueue `text_embed` jobs for many assets in batched SQL."""
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if not unique_ids:
        return []

    for start in range(0, len(unique_ids), _BULK_JOB_CHUNK_SIZE):
        chunk = unique_ids[start : start + _BULK_JOB_CHUNK_SIZE]
        key_by_aid = {aid: f"text_embed:{aid}" for aid in chunk}
        keys = list(key_by_aid.values())
        ph = ",".join("?" for _ in keys)

        existing_rows = conn.execute(
            f"""
            SELECT id, dedupe_key, status, priority
            FROM jobs
            WHERE dedupe_key IN ({ph})
              AND status IN ('queued', 'leased', 'running', 'paused')
            """,
            keys,
        ).fetchall()
        existing_by_key = {str(r["dedupe_key"]): r for r in existing_rows}

        to_upgrade: list[tuple[int, int]] = []
        to_insert: list[tuple[str, int, int, str, str, int, int]] = []
        for aid in chunk:
            dkey = key_by_aid[aid]
            existing = existing_by_key.get(dkey)
            if existing is not None:
                if str(existing["status"]) == "queued" and int(priority) < int(existing["priority"]):
                    to_upgrade.append((int(priority), int(existing["id"])))
            else:
                to_insert.append(
                    (
                        lane,
                        int(priority),
                        aid,
                        dkey,
                        f'{{"asset_id":{aid}}}',
                        int(max_attempts),
                        int(run_after_ms),
                    )
                )

        if to_upgrade:
            conn.executemany(
                """
                UPDATE jobs
                SET priority = MIN(priority, ?),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE id = ?
                  AND status = 'queued'
                """,
                to_upgrade,
            )

        if to_insert:
            conn.executemany(
                """
                INSERT OR IGNORE INTO jobs (
                    lane, job_type, priority, asset_id, approval_id,
                    dedupe_key, payload_json, status, max_attempts, run_after
                )
                VALUES (?, 'text_embed', ?, ?, NULL, ?, ?, 'queued', ?, ?)
                """,
                to_insert,
            )

    return unique_ids


def record_gpu_worker_heartbeat(
    conn: sqlite3.Connection,
    *,
    worker_id: str,
    hostname: str,
    gpu_name: str | None = None,
    vram_mb: int | None = None,
    cuda_available: bool = False,
    providers: list[str] | None = None,
    models: list[str] | None = None,
    active_job_id: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Persist remote GPU accelerator heartbeat in `app_settings` so API & Worker share live status."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    payload: dict[str, Any] = {
        "worker_id": str(worker_id),
        "hostname": str(hostname),
        "gpu_name": str(gpu_name) if gpu_name else None,
        "vram_mb": int(vram_mb) if vram_mb is not None else None,
        "cuda_available": bool(cuda_available),
        "providers": list(providers or []),
        "models": list(models or []),
        "active_job_id": int(active_job_id) if active_job_id is not None else None,
        "last_seen_ms": now,
    }
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (GPU_WORKER_STATUS_KEY, encoded),
    )
    return {**payload, "online": True, "last_seen_ago_sec": 0.0}


def get_gpu_worker_status(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
    ttl_ms: int = GPU_WORKER_HEARTBEAT_TTL_MS,
) -> dict[str, Any]:
    """Return live status of any connected external GPU worker (e.g. ProArt RTX 4070)."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    raw = get_setting(conn, GPU_WORKER_STATUS_KEY)
    if not raw:
        return {
            "online": False,
            "worker_id": None,
            "hostname": None,
            "gpu_name": None,
            "vram_mb": None,
            "cuda_available": False,
            "providers": [],
            "models": [],
            "active_job_id": None,
            "last_seen_ms": None,
            "last_seen_ago_sec": None,
        }
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            parsed = {}
    except json.JSONDecodeError:
        parsed = {}
    last_seen_ms = int(parsed.get("last_seen_ms") or 0)
    age_ms = max(0, now - last_seen_ms) if last_seen_ms > 0 else ttl_ms + 1
    online = last_seen_ms > 0 and age_ms <= ttl_ms
    return {
        "online": online,
        "worker_id": parsed.get("worker_id"),
        "hostname": parsed.get("hostname"),
        "gpu_name": parsed.get("gpu_name"),
        "vram_mb": parsed.get("vram_mb"),
        "cuda_available": bool(parsed.get("cuda_available", False)),
        "providers": list(parsed.get("providers") or []),
        "models": list(parsed.get("models") or []),
        "active_job_id": parsed.get("active_job_id"),
        "last_seen_ms": last_seen_ms or None,
        "last_seen_ago_sec": round(age_ms / 1000.0, 1) if last_seen_ms > 0 else None,
    }


def has_pending_gpu_work(conn: sqlite3.Connection) -> bool:
    """Return True if any queued/active GPU-accelerated job eligible for remote GPU exists."""
    placeholders = ",".join("?" for _ in GPU_ACCELERATED_JOB_TYPES)
    row = conn.execute(
        f"""
        SELECT 1
        FROM jobs
        WHERE job_type IN ({placeholders})
          AND status IN ('queued', 'leased', 'running')
          AND COALESCE(json_extract(payload_json, '$.compute_preference'), 'auto') != 'homelab_cpu'
        LIMIT 1
        """,
        GPU_ACCELERATED_JOB_TYPES,
    ).fetchone()
    return row is not None


def has_active_remote_gpu_workload(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
) -> bool:
    """Return True while a remote GPU worker is online and actively handling or queued for GPU work.

    Used by `vlm_local` so Homelab avoids waking up a remote `llama-server` sharing the same GPU
    (e.g. ProArt RTX 4070) in the middle of a CUDA RAW denoise / batch export run.
    """
    gpu_status = get_gpu_worker_status(conn, now_ms=now_ms)
    if not gpu_status["online"]:
        return False
    if gpu_status.get("active_job_id") is not None:
        return True
    return has_pending_gpu_work(conn)


def claim_gpu_job(
    conn: sqlite3.Connection,
    *,
    worker_id: str,
    lease_ttl_ms: int = 300_000,
    now_ms: int | None = None,
) -> dict[str, Any] | None:
    """Atomically claim one queued GPU-accelerated job (`batch_export_asset` or `raw_ai_denoise`)."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    placeholders = ",".join("?" for _ in GPU_ACCELERATED_JOB_TYPES)
    row = conn.execute(
        f"""
        UPDATE jobs
        SET status = 'leased',
            worker_id = ?,
            leased_at = ?,
            heartbeat_at = ?,
            lease_expires_at = ?,
            attempts = attempts + 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = (
            SELECT j.id
            FROM jobs j
            JOIN pipeline_lanes pl ON pl.lane = j.lane
            WHERE j.job_type IN ({placeholders})
              AND j.status = 'queued'
              AND j.run_after <= ?
              AND pl.state = 'running'
              AND pl.circuit_state = 'closed'
              AND COALESCE(json_extract(j.payload_json, '$.compute_preference'), 'auto') != 'homelab_cpu'
            ORDER BY j.priority ASC, j.run_after ASC, j.id ASC
            LIMIT 1
        )
        RETURNING *
        """,
        (worker_id, now, now, now + lease_ttl_ms, *GPU_ACCELERATED_JOB_TYPES, now),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["is_canary"] = False
    return result


def claim_job(
    conn: sqlite3.Connection,
    *,
    lane: str,
    worker_id: str,
    lease_ttl_ms: int = 60_000,
    now_ms: int | None = None,
    yield_gpu_jobs: bool = False,
) -> dict[str, Any] | None:
    """Atomically claim one job via Pattern E (normal closed circuit OR single-flight canary)."""
    now = current_time_ms() if now_ms is None else int(now_ms)

    # When an external GPU worker (e.g. ProArt RTX 4070) is online:
    # - If the GPU worker is actively executing a job (or owns a leased/running GPU job),
    #   yield ALL non-homelab_cpu GPU jobs unconditionally so Homelab CPU never steals later
    #   photos from an in-progress multi-photo batch.
    # - If the GPU worker is online but idle, yield fresh jobs for up to
    #   GPU_WORKER_YIELD_MAX_WAIT_SEC before auto-falling back to Homelab CPU.
    gpu_yield_clause = ""
    gpu_yield_params: tuple[Any, ...] = ()
    if yield_gpu_jobs:
        gpu_status = get_gpu_worker_status(conn, now_ms=now)
        if gpu_status["online"]:
            gpu_ph = ",".join("?" for _ in GPU_ACCELERATED_JOB_TYPES)
            gpu_busy = gpu_status.get("active_job_id") is not None
            if not gpu_busy and gpu_status.get("worker_id"):
                active_row = conn.execute(
                    f"""
                    SELECT 1 FROM jobs
                    WHERE worker_id = ?
                      AND job_type IN ({gpu_ph})
                      AND status IN ('leased', 'running')
                    LIMIT 1
                    """,
                    (str(gpu_status["worker_id"]), *GPU_ACCELERATED_JOB_TYPES),
                ).fetchone()
                gpu_busy = active_row is not None

            if gpu_busy:
                gpu_yield_clause = f"""
                      AND NOT (
                          j.job_type IN ({gpu_ph})
                          AND COALESCE(json_extract(j.payload_json, '$.compute_preference'), 'auto') != 'homelab_cpu'
                      )
                """
                gpu_yield_params = (*GPU_ACCELERATED_JOB_TYPES,)
            else:
                cutoff_iso = datetime.fromtimestamp(
                    max(0.0, (now / 1000.0) - GPU_WORKER_YIELD_MAX_WAIT_SEC),
                    tz=UTC,
                ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                gpu_yield_clause = f"""
                      AND NOT (
                          j.job_type IN ({gpu_ph})
                          AND COALESCE(json_extract(j.payload_json, '$.compute_preference'), 'auto') != 'homelab_cpu'
                          AND j.created_at > ?
                      )
                """
                gpu_yield_params = (*GPU_ACCELERATED_JOB_TYPES, cutoff_iso)

    # 1. Normal atomic single-statement lease (running lane + closed circuit + cloud defense-in-depth)
    row = conn.execute(
        f"""
        UPDATE jobs
        SET status = 'leased',
            worker_id = ?,
            leased_at = ?,
            heartbeat_at = ?,
            lease_expires_at = ?,
            attempts = attempts + 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = (
            SELECT j.id
            FROM jobs j
            JOIN pipeline_lanes pl ON pl.lane = j.lane
            WHERE j.lane = ?
              AND j.status = 'queued'
              AND j.run_after <= ?
              AND pl.state = 'running'
              AND pl.circuit_state = 'closed'
              {gpu_yield_clause}
              AND (j.lane != 'cloud_optin' OR (
                  COALESCE((SELECT value_json FROM app_settings WHERE key = 'offline_mode'), 'false') != 'true'
                  AND EXISTS (
                      SELECT 1 FROM ai_approvals ap
                      WHERE ap.id = j.approval_id
                        AND ap.status = 'approved'
                        AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                  )
              ))
            ORDER BY j.priority ASC, j.run_after ASC, j.id ASC
            LIMIT 1
        )
        RETURNING *
        """,
        (worker_id, now, now, now + lease_ttl_ms, lane, now, *gpu_yield_params),
    ).fetchone()
    if row is not None:
        result = dict(row)
        result["is_canary"] = False
        return result

    # 2. Pattern E Step 3a: Single-flight open -> half_open canary probe acquisition
    # Never acquire a cloud_optin canary probe while offline_mode is enabled.
    canary_lane = conn.execute(
        """
        UPDATE pipeline_lanes
        SET circuit_state = 'half_open',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = ?
          AND state = 'paused_circuit_breaker'
          AND circuit_state = 'open'
          AND circuit_open_until <= ?
          AND (
              lane != 'cloud_optin'
              OR COALESCE((SELECT value_json FROM app_settings WHERE key = 'offline_mode'), 'false') != 'true'
          )
        RETURNING lane
        """,
        (lane, now),
    ).fetchone()
    if canary_lane is None:
        return None

    # 3. Pattern E Step 3b: Claim exactly 1 canary job (does not burn attempts),
    # enforcing the exact same offline_mode and ai_approvals guardrails as Step 1.
    canary_row = conn.execute(
        """
        UPDATE jobs
        SET status = 'leased',
            worker_id = ?,
            leased_at = ?,
            heartbeat_at = ?,
            lease_expires_at = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = (
            SELECT j.id
            FROM jobs j
            WHERE j.lane = ?
              AND j.status = 'queued'
              AND j.run_after <= ?
              AND (j.lane != 'cloud_optin' OR (
                  COALESCE((SELECT value_json FROM app_settings WHERE key = 'offline_mode'), 'false') != 'true'
                  AND EXISTS (
                      SELECT 1 FROM ai_approvals ap
                      WHERE ap.id = j.approval_id
                        AND ap.status = 'approved'
                        AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                  )
              ))
            ORDER BY j.priority ASC, j.run_after ASC, j.id ASC
            LIMIT 1
        )
        RETURNING *
        """,
        (worker_id, now, now, now + lease_ttl_ms, lane, now),
    ).fetchone()
    if canary_row is None:
        # No eligible queued job to probe right now; return circuit to open so it never wedges.
        conn.execute(
            """
            UPDATE pipeline_lanes
            SET circuit_state = 'open',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ? AND circuit_state = 'half_open'
            """,
            (lane,),
        )
        return None

    result = dict(canary_row)
    result["is_canary"] = True
    return result


def heartbeat_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    worker_id: str,
    lease_ttl_ms: int = 60_000,
    now_ms: int | None = None,
) -> bool:
    """Extend lease_expires_at and mark job running for an active worker lease."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'running',
            heartbeat_at = ?,
            lease_expires_at = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
          AND worker_id = ?
          AND status IN ('leased', 'running')
        """,
        (now, now + lease_ttl_ms, job_id, worker_id),
    )
    return cur.rowcount > 0


def complete_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    worker_id: str | None = None,
) -> bool:
    """Mark a job succeeded, close any half-open circuit breaker, and consume finished cloud approvals."""
    if worker_id is not None:
        row = conn.execute(
            """
            UPDATE jobs
            SET status = 'succeeded',
                completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
              AND worker_id = ?
              AND status IN ('leased', 'running')
            RETURNING lane, job_type, approval_id
            """,
            (job_id, worker_id),
        ).fetchone()
    else:
        row = conn.execute(
            """
            UPDATE jobs
            SET status = 'succeeded',
                completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
              AND status IN ('leased', 'running')
            RETURNING lane, job_type, approval_id
            """,
            (job_id,),
        ).fetchone()

    if row is None:
        return False

    lane = str(row["lane"])
    conn.execute(
        """
        UPDATE pipeline_lanes
        SET state = CASE WHEN circuit_state = 'half_open' THEN 'running' ELSE state END,
            circuit_state = 'closed',
            circuit_open_until = NULL,
            consecutive_failures = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = ?
          AND (circuit_state != 'closed' OR consecutive_failures > 0)
        """,
        (lane,),
    )

    approval_id = row["approval_id"]
    # `cloud_ask` jobs are worker no-ops executed synchronously via POST /api/ask, which owns consuming the approval.
    if approval_id is not None and str(row["job_type"]) != "cloud_ask":
        has_remaining = conn.execute(
            """
            SELECT 1
            FROM jobs
            WHERE approval_id = ?
              AND status IN ('queued', 'leased', 'running', 'paused')
            LIMIT 1
            """,
            (int(approval_id),),
        ).fetchone()
        if has_remaining is None:
            conn.execute(
                """
                UPDATE ai_approvals
                SET status = 'consumed'
                WHERE id = ? AND status = 'approved'
                """,
                (int(approval_id),),
            )
    return True


def fail_job(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    error_code: str,
    error_message: str,
    now_ms: int | None = None,
    retry_delay_ms: int = 5_000,
    circuit_threshold: int = 3,
    circuit_base_backoff_ms: int = 15_000,
    circuit_max_backoff_ms: int = 300_000,
    permanent: bool = False,
) -> dict[str, Any]:
    """Handle job failure with no-retry-burn for LLAMA_OFFLINE/LLAMA_BUSY and circuit breaker."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    job = conn.execute(
        """
        SELECT j.id, j.lane, j.attempts, j.max_attempts,
               pl.circuit_state, pl.consecutive_failures
        FROM jobs j
        JOIN pipeline_lanes pl ON pl.lane = j.lane
        WHERE j.id = ?
        """,
        (job_id,),
    ).fetchone()
    if job is None:
        raise ValueError(f"Job {job_id} not found")

    lane = str(job["lane"])
    attempts = int(job["attempts"])
    max_attempts = int(job["max_attempts"])
    circuit_state = str(job["circuit_state"])
    consecutive_failures = int(job["consecutive_failures"])

    if error_code in NO_RETRY_BURN_CODES:
        # Never burn retry attempts on transient local VLM offline/busy states.
        # Normal claims incremented attempts by 1; half_open canary claims did not.
        restored_attempts = attempts if circuit_state == "half_open" else max(0, attempts - 1)
        next_run_after = now + retry_delay_ms

        conn.execute(
            """
            UPDATE jobs
            SET status = 'queued',
                attempts = ?,
                run_after = ?,
                worker_id = NULL,
                leased_at = NULL,
                lease_expires_at = NULL,
                error_code = ?,
                last_error = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (restored_attempts, next_run_after, error_code, error_message, job_id),
        )

        new_circuit_state = circuit_state
        if error_code in CIRCUIT_TRIP_CODES:
            new_failures = consecutive_failures + 1
            if circuit_state == "half_open" or new_failures >= circuit_threshold:
                exponent = max(0, new_failures - circuit_threshold)
                backoff = min(circuit_max_backoff_ms, circuit_base_backoff_ms * (2**exponent))
                new_circuit_state = "open"
                conn.execute(
                    """
                    UPDATE pipeline_lanes
                    SET state = 'paused_circuit_breaker',
                        circuit_state = 'open',
                        circuit_open_until = ?,
                        consecutive_failures = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE lane = ?
                    """,
                    (now + backoff, new_failures, lane),
                )
            else:
                conn.execute(
                    """
                    UPDATE pipeline_lanes
                    SET consecutive_failures = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE lane = ?
                    """,
                    (new_failures, lane),
                )
        elif circuit_state == "half_open":
            # LLAMA_BUSY during canary probe: re-open briefly without escalating failure count.
            new_circuit_state = "open"
            conn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'paused_circuit_breaker',
                    circuit_state = 'open',
                    circuit_open_until = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE lane = ?
                """,
                (now + retry_delay_ms, lane),
            )

        return {
            "job_id": job_id,
            "status": "queued",
            "attempts": restored_attempts,
            "circuit_state": new_circuit_state,
        }

    # Regular failure: escalate to dead_letter when permanent or attempts >= max_attempts
    if permanent or attempts >= max_attempts:
        new_status = "dead_letter"
        next_run_after = now
    else:
        new_status = "queued"
        next_run_after = now + retry_delay_ms * (2 ** max(0, attempts - 1))

    conn.execute(
        """
        UPDATE jobs
        SET status = ?,
            run_after = ?,
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            error_code = ?,
            last_error = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (new_status, next_run_after, error_code, error_message, job_id),
    )

    if circuit_state == "half_open":
        conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_circuit_breaker',
                circuit_state = 'open',
                circuit_open_until = ?,
                consecutive_failures = consecutive_failures + 1,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ?
            """,
            (now + circuit_base_backoff_ms, lane),
        )
        circuit_state = "open"

    return {
        "job_id": job_id,
        "status": new_status,
        "attempts": attempts,
        "circuit_state": circuit_state,
    }


def reap_stale_leases(conn: sqlite3.Connection, *, now_ms: int | None = None) -> int:
    """Reclaim jobs whose worker lease expired (Pattern E step 1)."""
    now = current_time_ms() if now_ms is None else int(now_ms)
    cur = conn.execute(
        """
        UPDATE jobs
        SET status = CASE WHEN attempts >= max_attempts THEN 'dead_letter' ELSE 'queued' END,
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            error_code = 'LEASE_EXPIRED',
            last_error = 'Worker heartbeat timed out',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE status IN ('leased', 'running')
          AND lease_expires_at < ?
        """,
        (now,),
    )
    return cur.rowcount


def reap_expired_cloud_approvals(
    conn: sqlite3.Connection,
    *,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Expire overdue cloud approvals and cancel leftover queued cloud_optin jobs."""
    now = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    ap_cur = conn.execute(
        """
        UPDATE ai_approvals
        SET status = 'expired'
        WHERE status = 'approved'
          AND expires_at IS NOT NULL
          AND expires_at <= ?
        """,
        (now_iso,),
    )

    job_cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'cancelled',
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            error_code = 'APPROVAL_EXPIRED',
            last_error = 'Cloud approval expired before execution',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = 'cloud_optin'
          AND status = 'queued'
          AND NOT EXISTS (
              SELECT 1 FROM ai_approvals ap
              WHERE ap.id = jobs.approval_id
                AND ap.status = 'approved'
                AND (ap.expires_at IS NULL OR ap.expires_at > ?)
          )
        """,
        (now_iso,),
    )
    return {
        "expired_approvals": int(ap_cur.rowcount),
        "cancelled_jobs": int(job_cur.rowcount),
    }


def _has_lane_pause_reason_column(conn: sqlite3.Connection) -> bool:
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(pipeline_lanes)").fetchall()}
        return "pause_reason" in cols
    except sqlite3.Error:
        return False


def pause_lane(conn: sqlite3.Connection, lane: str) -> bool:
    """Pause a specific pipeline lane by user request."""
    if _has_lane_pause_reason_column(conn):
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                pause_reason = 'user',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ?
            """,
            (lane,),
        )
    else:
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ?
            """,
            (lane,),
        )
    return cur.rowcount > 0


def pause_lane_for_reason(
    conn: sqlite3.Connection,
    lane: str,
    reason: Literal["thermal", "battery"],
) -> bool:
    """Auto-pause a currently running lane for a transient thermal/battery reason (never overwrites user pauses)."""
    if reason not in ("thermal", "battery"):
        raise ValueError(f"Unsupported transient pause_reason: {reason!r}")
    if _has_lane_pause_reason_column(conn):
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                pause_reason = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ? AND state = 'running'
            """,
            (reason, lane),
        )
    else:
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ? AND state = 'running'
            """,
            (lane,),
        )
    return cur.rowcount > 0


def set_lane_pause_reason(
    conn: sqlite3.Connection,
    lane: str,
    reason: Literal["thermal", "battery"],
) -> bool:
    """Switch pause_reason between transient thermal/battery holds without touching user pauses."""
    if not _has_lane_pause_reason_column(conn):
        return False
    cur = conn.execute(
        """
        UPDATE pipeline_lanes
        SET pause_reason = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = ?
          AND state = 'paused_user'
          AND pause_reason IN ('thermal', 'battery')
        """,
        (reason, lane),
    )
    return cur.rowcount > 0


def resume_lane_for_reason(
    conn: sqlite3.Connection,
    lane: str,
    reason: Literal["thermal", "battery"] | None = None,
) -> bool:
    """Auto-resume a lane paused by thermal/battery governance (never unpauses user pauses)."""
    if _has_lane_pause_reason_column(conn):
        if reason is not None:
            cur = conn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'running',
                    pause_reason = 'none',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE lane = ?
                  AND state = 'paused_user'
                  AND pause_reason = ?
                """,
                (lane, reason),
            )
        else:
            cur = conn.execute(
                """
                UPDATE pipeline_lanes
                SET state = 'running',
                    pause_reason = 'none',
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE lane = ?
                  AND state = 'paused_user'
                  AND pause_reason IN ('thermal', 'battery')
                """,
                (lane,),
            )
    else:
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'running',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ? AND state = 'paused_user'
            """,
            (lane,),
        )
    return cur.rowcount > 0


def resume_transient_paused_lanes(conn: sqlite3.Connection) -> list[str]:
    """Crash-safe startup recovery: resume any lanes left paused with pause_reason IN ('thermal', 'battery')."""
    if not _has_lane_pause_reason_column(conn):
        return []
    rows = conn.execute(
        """
        UPDATE pipeline_lanes
        SET state = 'running',
            pause_reason = 'none',
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE state = 'paused_user'
          AND pause_reason IN ('thermal', 'battery')
        RETURNING lane
        """
    ).fetchall()
    return [str(r["lane"]) for r in rows]


def resume_lane(conn: sqlite3.Connection, lane: str) -> bool:
    """Resume a specific pipeline lane (resets circuit breaker unless cloud_optin is offline)."""
    has_reason = _has_lane_pause_reason_column(conn)
    reason_sql = ", pause_reason = 'none'" if has_reason else ""
    if lane == "cloud_optin" and is_offline_mode(conn):
        cur = conn.execute(
            f"""
            UPDATE pipeline_lanes
            SET state = 'paused_offline'{reason_sql},
                circuit_state = 'closed',
                circuit_open_until = NULL,
                consecutive_failures = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = ?
            """,
            (lane,),
        )
        return cur.rowcount > 0

    cur = conn.execute(
        f"""
        UPDATE pipeline_lanes
        SET state = 'running'{reason_sql},
            circuit_state = 'closed',
            circuit_open_until = NULL,
            consecutive_failures = 0,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = ?
        """,
        (lane,),
    )
    return cur.rowcount > 0


def pause_all_lanes(conn: sqlite3.Connection) -> int:
    """Pause all non-urgent background lanes (or all lanes) on user request."""
    if _has_lane_pause_reason_column(conn):
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                pause_reason = 'user',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane != 'ui_urgent'
            """
        )
    else:
        cur = conn.execute(
            """
            UPDATE pipeline_lanes
            SET state = 'paused_user',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane != 'ui_urgent'
            """
        )
    return cur.rowcount


def resume_all_lanes(conn: sqlite3.Connection) -> int:
    """Resume all lanes (respecting global offline_mode for cloud_optin)."""
    has_reason = _has_lane_pause_reason_column(conn)
    reason_sql = ", pause_reason = 'none'" if has_reason else ""
    offline = is_offline_mode(conn)
    if offline:
        cur = conn.execute(
            f"""
            UPDATE pipeline_lanes
            SET state = CASE WHEN lane = 'cloud_optin' THEN 'paused_offline' ELSE 'running' END{reason_sql},
                circuit_state = 'closed',
                circuit_open_until = NULL,
                consecutive_failures = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """
        )
    else:
        cur = conn.execute(
            f"""
            UPDATE pipeline_lanes
            SET state = 'running'{reason_sql},
                circuit_state = 'closed',
                circuit_open_until = NULL,
                consecutive_failures = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """
        )
    return cur.rowcount


def set_lane_concurrency(conn: sqlite3.Connection, lane: str, concurrency_limit: int) -> bool:
    """Update concurrency_limit (>= 1) for a pipeline lane."""
    if concurrency_limit < 1:
        raise ValueError("concurrency_limit must be >= 1")
    cur = conn.execute(
        """
        UPDATE pipeline_lanes
        SET concurrency_limit = ?,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE lane = ?
        """,
        (concurrency_limit, lane),
    )
    return cur.rowcount > 0


def set_worker_effective_concurrency(
    conn: sqlite3.Connection,
    lanes: dict[str, tuple[int, int]],
    *,
    pid: int | None = None,
    now_ms: int | None = None,
    cpu_count: int | None = None,
    cpu_budget: int | None = None,
    on_ac_power: bool | None = None,
) -> None:
    """Persist live worker effective lane concurrencies without mutating baseline limits or settings_version.

    `lanes` maps `lane_name -> (effective_concurrency, baseline_concurrency)`.
    """
    ts_ms = current_time_ms() if now_ms is None else int(now_ms)
    payload: dict[str, Any] = {
        "updated_at_ms": ts_ms,
        "lanes": {
            str(lane): {
                "effective": max(1, int(eff)),
                "baseline": max(1, int(base)),
            }
            for lane, (eff, base) in lanes.items()
        },
    }
    if pid is not None:
        payload["pid"] = int(pid)
    if cpu_count is not None:
        payload["cpu_count"] = int(cpu_count)
    if cpu_budget is not None:
        payload["cpu_budget"] = int(cpu_budget)
    if on_ac_power is not None:
        payload["on_ac_power"] = bool(on_ac_power)

    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (WORKER_EFFECTIVE_CONCURRENCY_KEY, json.dumps(payload, separators=(",", ":"))),
    )


def clear_worker_effective_concurrency(conn: sqlite3.Connection) -> None:
    """Remove persisted live worker effective concurrency state on clean shutdown."""
    conn.execute(
        "DELETE FROM app_settings WHERE key = ?",
        (WORKER_EFFECTIVE_CONCURRENCY_KEY,),
    )


def set_worker_thermal_status(
    conn: sqlite3.Connection,
    status: ThermalStatusOut,
    *,
    pid: int | None = None,
    now_ms: int | None = None,
) -> None:
    """Persist live worker thermal telemetry without bumping settings_version."""
    ts_ms = current_time_ms() if now_ms is None else int(now_ms)
    payload: dict[str, Any] = {
        "updated_at_ms": ts_ms,
        "thermal": status.model_dump(),
    }
    if pid is not None:
        payload["pid"] = int(pid)
    conn.execute(
        """
        INSERT INTO app_settings (key, value_json, updated_at)
        VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (WORKER_THERMAL_STATUS_KEY, json.dumps(payload, separators=(",", ":"))),
    )


def clear_worker_thermal_status(conn: sqlite3.Connection) -> None:
    """Remove persisted live worker thermal telemetry on clean shutdown."""
    conn.execute(
        "DELETE FROM app_settings WHERE key = ?",
        (WORKER_THERMAL_STATUS_KEY,),
    )


def _read_live_thermal_status(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
    ttl_ms: int = WORKER_THERMAL_STATUS_TTL_MS,
) -> ThermalStatusOut | None:
    """Return fresh live worker thermal status if within TTL, else None."""
    raw = get_setting(conn, WORKER_THERMAL_STATUS_KEY)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None

    updated_at_ms = parsed.get("updated_at_ms")
    if not isinstance(updated_at_ms, (int, float)):
        return None
    now = current_time_ms() if now_ms is None else int(now_ms)
    if abs(now - int(updated_at_ms)) > max(1, int(ttl_ms)):
        return None

    raw_thermal = parsed.get("thermal")
    if not isinstance(raw_thermal, dict):
        return None
    try:
        return ThermalStatusOut.model_validate(raw_thermal)
    except Exception:
        return None


def _read_live_effective_concurrencies(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
    ttl_ms: int = WORKER_EFFECTIVE_CONCURRENCY_TTL_MS,
) -> dict[str, tuple[int, int | None]]:
    """Return fresh live `lane -> (effective, recorded_baseline)` overrides from active worker."""
    raw = get_setting(conn, WORKER_EFFECTIVE_CONCURRENCY_KEY)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}

    updated_at_ms = parsed.get("updated_at_ms")
    if not isinstance(updated_at_ms, (int, float)):
        return {}
    now = current_time_ms() if now_ms is None else int(now_ms)
    if abs(now - int(updated_at_ms)) > max(1, int(ttl_ms)):
        return {}

    raw_lanes = parsed.get("lanes")
    if not isinstance(raw_lanes, dict):
        return {}

    result: dict[str, tuple[int, int | None]] = {}
    for lane, entry in raw_lanes.items():
        if isinstance(entry, dict):
            eff_raw = entry.get("effective")
            base_raw = entry.get("baseline")
            if isinstance(eff_raw, (int, float)) and int(eff_raw) >= 1:
                base_val = int(base_raw) if isinstance(base_raw, (int, float)) and int(base_raw) >= 1 else None
                result[str(lane)] = (int(eff_raw), base_val)
        elif isinstance(entry, (int, float)) and int(entry) >= 1:
            result[str(lane)] = (int(entry), None)
    return result


def _has_job_lane_status_counts(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'job_lane_status_counts'"
    ).fetchone()
    return row is not None


def _read_cloud_optin_queued_split(conn: sqlite3.Connection) -> tuple[int, int]:
    """Split queued cloud_optin jobs into (active_approved, expired_or_unapproved) via partial index."""
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE
                WHEN EXISTS (
                    SELECT 1 FROM ai_approvals ap
                    WHERE ap.id = j.approval_id
                      AND ap.status = 'approved'
                      AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ) THEN 1 ELSE 0 END), 0) AS active_cnt,
            COALESCE(SUM(CASE
                WHEN NOT EXISTS (
                    SELECT 1 FROM ai_approvals ap
                    WHERE ap.id = j.approval_id
                      AND ap.status = 'approved'
                      AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ) THEN 1 ELSE 0 END), 0) AS expired_cnt
        FROM jobs j
        WHERE j.lane = 'cloud_optin'
          AND j.status = 'queued'
        """
    ).fetchone()
    if row is None:
        return (0, 0)
    return (int(row["active_cnt"]), int(row["expired_cnt"]))


def get_pipeline_status(
    conn: sqlite3.Connection,
    *,
    llama_status: LlamaStatusOut | None = None,
) -> PipelineStatus:
    """Return full pipeline lane states and aggregate job counts."""
    live_effective = _read_live_effective_concurrencies(conn)
    if _has_job_lane_status_counts(conn):
        raw_lane_rows = conn.execute(
            """
            SELECT
                pl.lane,
                pl.lane_order,
                pl.state,
                pl.concurrency_limit,
                pl.circuit_state,
                pl.circuit_open_until,
                pl.consecutive_failures,
                COALESCE(SUM(CASE WHEN c.status = 'queued' THEN c.cnt ELSE 0 END), 0) AS queued_cnt,
                0 AS expired_queued_cnt,
                COALESCE(SUM(CASE WHEN c.status IN ('leased', 'running') THEN c.cnt ELSE 0 END), 0) AS running_cnt,
                COALESCE(SUM(CASE WHEN c.status = 'succeeded' THEN c.cnt ELSE 0 END), 0) AS succeeded_cnt,
                COALESCE(SUM(CASE WHEN c.status = 'failed' THEN c.cnt ELSE 0 END), 0) AS retrying_cnt,
                COALESCE(SUM(CASE WHEN c.status = 'dead_letter' THEN c.cnt ELSE 0 END), 0) AS dead_letter_cnt
            FROM pipeline_lanes pl
            LEFT JOIN job_lane_status_counts c ON c.lane = pl.lane
            GROUP BY pl.lane
            ORDER BY pl.lane_order ASC
            """
        ).fetchall()
        lane_rows = [dict(r) for r in raw_lane_rows]
        for row_dict in lane_rows:
            if row_dict["lane"] == "cloud_optin" and int(row_dict["queued_cnt"]) > 0:
                active_cnt, expired_cnt = _read_cloud_optin_queued_split(conn)
                row_dict["queued_cnt"] = active_cnt
                row_dict["expired_queued_cnt"] = expired_cnt
    else:
        lane_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    pl.lane,
                    pl.lane_order,
                    pl.state,
                    pl.concurrency_limit,
                    pl.circuit_state,
                    pl.circuit_open_until,
                    pl.consecutive_failures,
                    COALESCE(SUM(CASE
                        WHEN j.status = 'queued' AND (
                            j.lane != 'cloud_optin'
                            OR EXISTS (
                                SELECT 1 FROM ai_approvals ap
                                WHERE ap.id = j.approval_id
                                  AND ap.status = 'approved'
                                  AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                            )
                        ) THEN 1 ELSE 0 END), 0) AS queued_cnt,
                    COALESCE(SUM(CASE
                        WHEN j.status = 'queued' AND j.lane = 'cloud_optin' AND NOT EXISTS (
                            SELECT 1 FROM ai_approvals ap
                            WHERE ap.id = j.approval_id
                              AND ap.status = 'approved'
                              AND (ap.expires_at IS NULL OR ap.expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                        ) THEN 1 ELSE 0 END), 0) AS expired_queued_cnt,
                    COALESCE(SUM(CASE WHEN j.status IN ('leased', 'running') THEN 1 ELSE 0 END), 0) AS running_cnt,
                    COALESCE(SUM(CASE WHEN j.status = 'succeeded' THEN 1 ELSE 0 END), 0) AS succeeded_cnt,
                    COALESCE(SUM(CASE WHEN j.status = 'failed' THEN 1 ELSE 0 END), 0) AS retrying_cnt,
                    COALESCE(SUM(CASE WHEN j.status = 'dead_letter' THEN 1 ELSE 0 END), 0) AS dead_letter_cnt
                FROM pipeline_lanes pl
                LEFT JOIN jobs j ON j.lane = pl.lane
                GROUP BY pl.lane
                ORDER BY pl.lane_order ASC
                """
            ).fetchall()
        ]

    lanes: list[LaneState] = []
    total_retrying = 0
    total_dead_letter = 0
    for r in lane_rows:
        lane_name = str(r["lane"])
        lane_state = str(r["state"])
        db_limit = int(r["concurrency_limit"])
        effective_limit = db_limit
        live_entry = live_effective.get(lane_name)
        if lane_state == "running" and live_entry is not None:
            eff_val, recorded_base = live_entry
            if recorded_base is None or recorded_base == db_limit:
                effective_limit = max(1, eff_val)
        retrying_cnt = int(r["retrying_cnt"])
        dead_letter_cnt = int(r["dead_letter_cnt"])
        total_retrying += retrying_cnt
        total_dead_letter += dead_letter_cnt
        lanes.append(
            LaneState(
                lane=lane_name,
                lane_order=int(r["lane_order"]),
                state=lane_state,
                concurrency_limit=effective_limit,
                circuit_state=r["circuit_state"],
                circuit_open_until=r["circuit_open_until"],
                consecutive_failures=int(r["consecutive_failures"]),
                queued=int(r["queued_cnt"]),
                expired_queued=int(r["expired_queued_cnt"]),
                running=int(r["running_cnt"]),
                succeeded=int(r["succeeded_cnt"]),
                failed=retrying_cnt + dead_letter_cnt,
            )
        )

    vlm_lane = next((lane for lane in lanes if lane.lane == "vlm_local"), None)
    cloud_lane = next((lane for lane in lanes if lane.lane == "cloud_optin"), None)
    if vlm_lane is not None and cloud_lane is not None:
        cloud_covered_vlm_queued = _count_cloud_covered_vlm_queued(
            conn,
            vlm_local_queued=vlm_lane.queued,
            cloud_optin_queued=cloud_lane.queued,
            cloud_optin_active=cloud_lane.running,
        )
        if cloud_covered_vlm_queued > 0:
            vlm_lane.queued = max(0, vlm_lane.queued - cloud_covered_vlm_queued)
            vlm_lane.cloud_covered_queued = cloud_covered_vlm_queued

    counts = PipelineCounts(
        queued=sum(lane.queued for lane in lanes),
        running=sum(lane.running for lane in lanes),
        succeeded=sum(lane.succeeded for lane in lanes),
        failed=total_retrying,
        dead_letter=total_dead_letter,
    )

    if llama_status is None:
        base_url = get_setting(conn, "vlm_base_url", "http://127.0.0.1:1234") or (
            "http://127.0.0.1:1234"
        )
        llama_status = LlamaStatusOut(
            reachable=False,
            base_url=base_url,
            loaded_models=[],
            active_model=None,
        )

    thermal_status = _read_live_thermal_status(conn)

    return PipelineStatus(
        lanes=lanes,
        counts=counts,
        llama_status=llama_status,
        offline_mode=is_offline_mode(conn),
        thermal_status=thermal_status,
    )


def list_dead_letter_jobs(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
) -> list[DeadLetterJobOut]:
    """List dead-lettered background jobs ordered newest failure first."""
    clamped = max(1, min(int(limit), 500))
    rows = conn.execute(
        """
        SELECT
            j.id, j.lane, j.job_type, j.asset_id,
            a.filename AS asset_filename,
            a.rel_path AS asset_rel_path,
            j.attempts, j.error_code, j.last_error, j.updated_at
        FROM jobs j
        LEFT JOIN assets a ON a.id = j.asset_id
        WHERE j.status = 'dead_letter'
        ORDER BY j.updated_at DESC, j.id DESC
        LIMIT ?
        """,
        (clamped,),
    ).fetchall()
    return [
        DeadLetterJobOut(
            id=int(r["id"]),
            lane=str(r["lane"]),
            job_type=str(r["job_type"]),
            asset_id=int(r["asset_id"]) if r["asset_id"] is not None else None,
            asset_filename=str(r["asset_filename"]) if r["asset_filename"] is not None else None,
            asset_rel_path=str(r["asset_rel_path"]) if r["asset_rel_path"] is not None else None,
            attempts=int(r["attempts"]),
            error_code=r["error_code"],
            last_error=r["last_error"],
            updated_at=str(r["updated_at"]),
        )
        for r in rows
    ]


def retry_dead_letter_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Re-queue a failed or dead-lettered job with reset attempt counter.

    If the retried job belongs to a cloud approval that was already marked ``consumed``
    (e.g. after sibling jobs in a bulk batch completed) and has not expired, re-open
    that approval to ``approved`` so the operator-initiated retry can execute cleanly.
    """
    row = conn.execute(
        """
        SELECT approval_id
        FROM jobs
        WHERE id = ?
          AND status IN ('dead_letter', 'failed')
        """,
        (job_id,),
    ).fetchone()
    if row is None:
        return False

    cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'queued',
            attempts = 0,
            run_after = 0,
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            error_code = NULL,
            last_error = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
          AND status IN ('dead_letter', 'failed')
        """,
        (job_id,),
    )
    if cur.rowcount <= 0:
        return False

    approval_id = row["approval_id"]
    if approval_id is not None:
        conn.execute(
            """
            UPDATE ai_approvals
            SET status = 'approved'
            WHERE id = ?
              AND status = 'consumed'
              AND (expires_at IS NULL OR expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            """,
            (int(approval_id),),
        )
    return True


def cancel_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Cancel/dismiss a queued, paused, failed, or dead-lettered job."""
    cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'cancelled',
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
          AND status IN ('queued', 'paused', 'failed', 'dead_letter')
        """,
        (job_id,),
    )
    return cur.rowcount > 0


def retry_all_dead_letter_jobs(conn: sqlite3.Connection) -> int:
    """Re-queue all failed and dead-lettered jobs with reset attempt counters."""
    approval_rows = conn.execute(
        """
        SELECT DISTINCT approval_id
        FROM jobs
        WHERE status IN ('dead_letter', 'failed')
          AND approval_id IS NOT NULL
        """
    ).fetchall()

    cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'queued',
            attempts = 0,
            run_after = 0,
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            error_code = NULL,
            last_error = NULL,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE status IN ('dead_letter', 'failed')
        """
    )
    count = int(cur.rowcount)

    if count > 0 and approval_rows:
        conn.executemany(
            """
            UPDATE ai_approvals
            SET status = 'approved'
            WHERE id = ?
              AND status = 'consumed'
              AND (expires_at IS NULL OR expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            """,
            [(int(r["approval_id"]),) for r in approval_rows],
        )
    return count


def dismiss_all_dead_letter_jobs(conn: sqlite3.Connection) -> int:
    """Cancel/dismiss all failed and dead-lettered jobs."""
    cur = conn.execute(
        """
        UPDATE jobs
        SET status = 'cancelled',
            worker_id = NULL,
            leased_at = NULL,
            lease_expires_at = NULL,
            completed_at = COALESCE(completed_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE status IN ('dead_letter', 'failed')
        """
    )
    return int(cur.rowcount)


def prune_old_jobs(
    conn: sqlite3.Connection,
    *,
    older_than_days: int = 7,
    now_utc: datetime | None = None,
) -> int:
    """Delete succeeded and cancelled jobs older than `older_than_days` (keeps jobs table lean)."""
    days = max(0, int(older_than_days))
    now = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    cutoff_iso = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    cur = conn.execute(
        """
        DELETE FROM jobs
        WHERE status IN ('succeeded', 'cancelled')
          AND (
              (completed_at IS NOT NULL AND completed_at < ?)
              OR (completed_at IS NULL AND updated_at < ?)
          )
        """,
        (cutoff_iso, cutoff_iso),
    )
    return int(cur.rowcount)


def record_journal_event(
    conn: sqlite3.Connection,
    event_name: str,
    payload: dict[str, Any],
    *,
    max_rows: int = 2000,
) -> int | None:
    """Insert a cross-process SSE event into `event_journal` and prune old ring-buffer entries."""
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    ts_ms = current_time_ms()
    try:
        cur = conn.execute(
            """
            INSERT INTO event_journal (event_name, payload_json, created_at_ms)
            VALUES (?, ?, ?)
            RETURNING seq
            """,
            (str(event_name), encoded, ts_ms),
        )
        row = cur.fetchone()
        if row is None:
            return None
        seq = int(row["seq"])
        cap = max(100, int(max_rows))
        if seq > cap and (seq % 100 == 0 or seq - cap <= 50):
            conn.execute("DELETE FROM event_journal WHERE seq <= ?", (seq - cap,))
        return seq
    except sqlite3.OperationalError:
        # Older DB fixture prior to migration 0017
        return None
