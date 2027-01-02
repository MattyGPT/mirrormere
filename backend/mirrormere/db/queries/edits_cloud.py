"""Dual-track non-destructive edits, variants, 5-layer cloud approvals & append-only usage ledger."""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

if TYPE_CHECKING:
    from mirrormere.db.connection import Database

from mirrormere.db.queries.faces import (
    resolve_likeness_references_by_face_ids,
    select_likeness_references,
)
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.settings import get_setting, is_offline_mode
from mirrormere.models import (
    ActiveCloudJobOut,
    AssetEditsResponse,
    AssetVariantOut,
    CloudApprovalOut,
    CloudApprovalResultResponse,
    CloudApproveRequest,
    CloudBurstScoreResultOut,
    CloudEstimateRequest,
    CloudEstimateResponse,
    CloudLedgerEntryOut,
    CloudLedgerStatus,
    CloudOutputResolution,
    CloudProvider,
    CloudSpendSummaryResponse,
    EditProposalOut,
    EditStackOut,
    LikenessReferenceOut,
    ParametricRecipe,
)
from mirrormere.secrets import (
    ANTHROPIC_API_KEY_NAME,
    GEMINI_API_KEY_NAME,
    OPENAI_COMPAT_API_KEY_NAME,
    get_secret_status,
)

MAX_CLOUD_PROXY_LONG_EDGE = 2560
APPROVAL_TTL_MINUTES = 30
BULK_TAG_APPROVAL_TTL_HOURS = 12
LARGE_BULK_TAG_ASSET_THRESHOLD = 1_000
LARGE_BULK_TAG_APPROVAL_TTL_HOURS = 14 * 24  # 14 days for multi-day / paused bulk runs
DEFAULT_CLOUD_TAG_MODEL = "gemini-3.8-flash"
DEFAULT_OPENAI_COMPAT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_COMPAT_MODEL = "gpt-4.1-mini"
DEFAULT_OPENAI_COMPAT_INPUT_PRICE_PER_M = 0.40
DEFAULT_OPENAI_COMPAT_OUTPUT_PRICE_PER_M = 1.60
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-4-5"
DEFAULT_ANTHROPIC_REASONING_MODEL = "claude-sonnet-4-6"
DEFAULT_BULK_TAG_BATCH_LIMIT = 500
MAX_BULK_TAG_BATCH_LIMIT = 500_000
ESTIMATE_MAX_RETURNED_ASSET_IDS = 1_000
MAX_CLOUD_BOOK_CURATE_CANDIDATES = 250
BULK_ENQUEUE_TX_CHUNK_SIZE = 2_500

# Thread-safe bounded cache of parsed asset_ids sets for large approvals (>16 KB JSON)
# so concurrent cloud workers don't re-parse 100k+ IDs under the SQLite write lock.
_LARGE_APPROVAL_JSON_CACHE_MIN_BYTES = 16_384
_LARGE_APPROVAL_IDS_CACHE_MAX_ENTRIES = 16
_LARGE_APPROVAL_IDS_CACHE: OrderedDict[tuple[int, int, int], frozenset[int]] = OrderedDict()
_LARGE_APPROVAL_IDS_CACHE_LOCK = threading.Lock()

# Verified Dec 2026 pricing (USD per 1M tokens)
_TEXT_MODEL_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-nano-banana-3": (1.50, 7.50),
    "gemini-3-pro-image": (2.00, 12.00),
}

# Built-in OpenAI-compatible pricing table (USD per 1M tokens); unknown models fall back
# to user-configured openai_compat_input_price_per_m / openai_compat_output_price_per_m.
_OPENAI_COMPAT_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}

# Built-in Anthropic Claude pricing table (USD per 1M tokens, matched by exact ID or prefix)
_ANTHROPIC_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-3-7-sonnet": (3.00, 15.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-opus-4-1": (15.00, 75.00),
    "claude-opus-4": (15.00, 75.00),
}

# Verified Dec 2026 per-image generative output pricing (USD)
_IMAGE_GEN_PRICING_PER_IMAGE: dict[str, dict[CloudOutputResolution, float]] = {
    "gemini-nano-banana-3": {"1K": 0.0336, "2K": 0.0504, "4K": 0.1130},
    "gemini-3-pro-image": {"1K": 0.0500, "2K": 0.0800, "4K": 0.1600},
}

_PROXY_TIER_SPECS: dict[str, tuple[int, float, int]] = {
    # tier: (max_long_edge_px, avg_payload_mb, avg_input_tokens_per_image)
    "micro_320": (320, 0.02, 280),
    "grid_640": (640, 0.05, 560),
    "vlm_1024": (1024, 0.14, 1120),
    "loupe_2560": (2560, 0.45, 2240),
}


class CloudGuardrailError(ValueError):
    """Raised when any of the 5 cloud privacy/budget guardrails refuses an operation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _utc_now(now_utc: datetime | None = None) -> datetime:
    return datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _row_to_edit_stack(row: sqlite3.Row) -> EditStackOut:
    recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
    keys = set(row.keys())
    return EditStackOut(
        id=int(row["id"]),
        asset_id=int(row["asset_id"]),
        version=int(row["version"]),
        is_active=bool(row["is_active"]),
        source=str(row["source"]) if "source" in keys and row["source"] else "user",
        note=row["note"] if "note" in keys else None,
        recipe=recipe,
        base_proposal_id=(
            int(row["base_proposal_id"]) if row["base_proposal_id"] is not None else None
        ),
        shadow_xmp_rel_path=row["shadow_xmp_rel_path"],
        last_exported_xmp_at=row["last_exported_xmp_at"],
        created_at=str(row["created_at"]),
    )


def _row_to_proposal(row: sqlite3.Row) -> EditProposalOut:
    recipe: ParametricRecipe | None = None
    if row["recipe_json"]:
        recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
    keys = set(row.keys())
    target_bbox: dict[str, Any] | list[float] | None = None
    raw_bbox = row["target_bbox_json"] if "target_bbox_json" in keys else None
    if raw_bbox:
        try:
            target_bbox = json.loads(str(raw_bbox))
        except json.JSONDecodeError:
            target_bbox = None

    cleanup_instruction = row["cleanup_instruction"] if "cleanup_instruction" in keys else None
    if cleanup_instruction is None and row["generative_plan_json"]:
        try:
            gplan = json.loads(str(row["generative_plan_json"]))
            if isinstance(gplan, dict) and gplan.get("instruction"):
                cleanup_instruction = str(gplan["instruction"])
            if target_bbox is None and isinstance(gplan, dict) and gplan.get("target_bbox"):
                target_bbox = gplan["target_bbox"]
        except json.JSONDecodeError:
            pass

    return EditProposalOut(
        id=int(row["id"]),
        asset_id=int(row["asset_id"]),
        track=row["track"],
        source=row["source"],
        approval_id=int(row["approval_id"]) if row["approval_id"] is not None else None,
        title=str(row["title"]),
        rationale=row["rationale"],
        status=row["status"],
        recipe=recipe,
        cleanup_instruction=cleanup_instruction,
        target_bbox=target_bbox,
        created_at=str(row["created_at"]),
        decided_at=row["decided_at"],
    )


def _row_to_variant(row: sqlite3.Row) -> AssetVariantOut:
    vid = int(row["id"])
    keys = set(row.keys())
    prompt_text = (
        row["prompt_text"]
        if "prompt_text" in keys and row["prompt_text"] is not None
        else row["instruction_prompt"]
    )
    is_active = bool(row["is_active"]) if "is_active" in keys else (row["status"] != "deleted")
    source_asset_ids: list[int] = []
    if "source_asset_ids_json" in keys and row["source_asset_ids_json"]:
        try:
            parsed_src = json.loads(str(row["source_asset_ids_json"]))
            if isinstance(parsed_src, list):
                source_asset_ids = [int(x) for x in parsed_src]
        except (ValueError, TypeError, json.JSONDecodeError):
            source_asset_ids = []
    reference_face_ids: list[int] = []
    if "reference_face_ids_json" in keys and row["reference_face_ids_json"]:
        try:
            parsed_refs = json.loads(str(row["reference_face_ids_json"]))
            if isinstance(parsed_refs, list):
                reference_face_ids = [int(x) for x in parsed_refs]
        except (ValueError, TypeError, json.JSONDecodeError):
            reference_face_ids = []
    is_ai_generated = (
        bool(row["is_ai_generated"])
        if "is_ai_generated" in keys and row["is_ai_generated"] is not None
        else (row["variant_type"] != "rendered_export")
    )
    return AssetVariantOut(
        id=vid,
        asset_id=int(row["asset_id"]),
        variant_type=row["variant_type"],
        proposal_id=int(row["proposal_id"]) if row["proposal_id"] is not None else None,
        approval_id=int(row["approval_id"]) if row["approval_id"] is not None else None,
        usage_ledger_id=int(row["usage_ledger_id"]) if row["usage_ledger_id"] is not None else None,
        model_id=row["model_id"],
        prompt_text=prompt_text,
        source_asset_ids=source_asset_ids,
        reference_face_ids=reference_face_ids,
        is_ai_generated=is_ai_generated,
        rel_path=str(row["rel_path"]),
        variant_url=f"/media/variant/{vid}",
        format=row["format"],
        width=int(row["width"]),
        height=int(row["height"]),
        byte_size=int(row["byte_size"]),
        sha256=str(row["sha256"]),
        status=row["status"],
        is_active=is_active,
        created_at=str(row["created_at"]),
    )


# ============================================================================
# Track 1 Parametric Edit Stacks, Proposals & Track 2 Generative Variants
# ============================================================================


def get_active_edit_stack(conn: sqlite3.Connection, asset_id: int) -> EditStackOut | None:
    row = conn.execute(
        """
        SELECT * FROM asset_edit_stacks
        WHERE asset_id = ? AND is_active = 1
        ORDER BY version DESC
        LIMIT 1
        """,
        (asset_id,),
    ).fetchone()
    return _row_to_edit_stack(row) if row is not None else None


def list_edit_proposals(conn: sqlite3.Connection, asset_id: int) -> list[EditProposalOut]:
    rows = conn.execute(
        """
        SELECT * FROM edit_proposals
        WHERE asset_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (asset_id,),
    ).fetchall()
    return [_row_to_proposal(r) for r in rows]


def list_asset_variants(conn: sqlite3.Connection, asset_id: int) -> list[AssetVariantOut]:
    rows = conn.execute(
        """
        SELECT * FROM asset_variants
        WHERE asset_id = ? AND status != 'deleted'
        ORDER BY created_at DESC, id DESC
        """,
        (asset_id,),
    ).fetchall()
    return [_row_to_variant(r) for r in rows]


def get_asset_variant(conn: sqlite3.Connection, variant_id: int) -> AssetVariantOut | None:
    row = conn.execute("SELECT * FROM asset_variants WHERE id = ?", (variant_id,)).fetchone()
    return _row_to_variant(row) if row is not None else None


_AI_APPROVALS_HAS_PROMPT_CACHE_MAX = 256
_AI_APPROVALS_HAS_PROMPT_CACHE: OrderedDict[tuple[str, int], bool] = OrderedDict()
_AI_APPROVALS_SCHEMA_LOCK = threading.Lock()


def clear_edits_cloud_schema_cache() -> None:
    """Clear the cached `ai_approvals.instruction_prompt` schema probe."""
    with _AI_APPROVALS_SCHEMA_LOCK:
        _AI_APPROVALS_HAS_PROMPT_CACHE.clear()


def _ai_approvals_schema_key(conn: sqlite3.Connection) -> tuple[str, int]:
    db_file = ""
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row["name"] == "main":
            db_file = str(row["file"] or "")
            break
    schema_ver = int(conn.execute("PRAGMA schema_version").fetchone()[0])
    return (db_file or f":memory:{id(conn)}", schema_ver)


def _ai_approvals_has_instruction_prompt(conn: sqlite3.Connection) -> bool:
    conn_key = _ai_approvals_schema_key(conn)
    with _AI_APPROVALS_SCHEMA_LOCK:
        cached = _AI_APPROVALS_HAS_PROMPT_CACHE.get(conn_key)
        if cached is not None:
            _AI_APPROVALS_HAS_PROMPT_CACHE.move_to_end(conn_key)
            return cached

    cols = conn.execute("PRAGMA table_info(ai_approvals)").fetchall()
    has_col = any(str(row["name"]) == "instruction_prompt" for row in cols)
    with _AI_APPROVALS_SCHEMA_LOCK:
        _AI_APPROVALS_HAS_PROMPT_CACHE[conn_key] = has_col
        _AI_APPROVALS_HAS_PROMPT_CACHE.move_to_end(conn_key)
        while len(_AI_APPROVALS_HAS_PROMPT_CACHE) > _AI_APPROVALS_HAS_PROMPT_CACHE_MAX:
            _AI_APPROVALS_HAS_PROMPT_CACHE.popitem(last=False)
    return has_col


def _invalidate_instruction_prompt_cache(conn: sqlite3.Connection) -> None:
    conn_key = _ai_approvals_schema_key(conn)
    with _AI_APPROVALS_SCHEMA_LOCK:
        _AI_APPROVALS_HAS_PROMPT_CACHE.pop(conn_key, None)


def normalize_instruction_prompt(text: str | None) -> str:
    """Normalize a cloud edit prompt for duplicate-guard comparison."""
    return " ".join((text or "").strip().lower().split())


def list_active_cloud_jobs_for_asset(
    conn: sqlite3.Connection,
    asset_id: int,
) -> list[ActiveCloudJobOut]:
    """Return active (queued/leased/running) cloud_optin jobs targeting a given photo.

    Uses `idx_jobs_asset` directly for single-asset jobs and avoids non-sargable
    `json_extract` full scans across bulk `cloud_vlm_tag` queues.
    """
    target_id = int(asset_id)

    def _run_queries(has_prompt_col: bool) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        prompt_select = (
            "a.instruction_prompt AS approval_instruction_prompt"
            if has_prompt_col
            else "NULL AS approval_instruction_prompt"
        )
        direct_rows = conn.execute(
            f"""
            SELECT
                j.id AS job_id,
                j.job_type,
                j.status,
                j.payload_json,
                j.created_at,
                j.leased_at,
                a.provider AS approval_provider,
                a.model_id AS approval_model_id,
                {prompt_select}
            FROM jobs j
            LEFT JOIN ai_approvals a ON a.id = j.approval_id
            WHERE j.asset_id = ?
              AND j.lane = 'cloud_optin'
              AND j.status IN ('queued', 'leased', 'running')
            ORDER BY j.created_at ASC, j.id ASC
            """,
            (target_id,),
        ).fetchall()

        multi_rows = conn.execute(
            f"""
            SELECT
                j.id AS job_id,
                j.job_type,
                j.status,
                j.payload_json,
                j.created_at,
                j.leased_at,
                a.id AS approval_id,
                a.asset_ids_json AS approval_asset_ids_json,
                a.provider AS approval_provider,
                a.model_id AS approval_model_id,
                {prompt_select}
            FROM ai_approvals a
            JOIN jobs j ON j.approval_id = a.id
            WHERE a.operation_type IN (
                'cloud_edit_propose',
                'cloud_cleanup_nano',
                'cloud_burst_score',
                'cloud_synthesize_best'
            )
              AND j.lane = 'cloud_optin'
              AND j.status IN ('queued', 'leased', 'running')
              AND (j.asset_id IS NULL OR j.asset_id != ?)
            ORDER BY j.created_at ASC, j.id ASC
            """,
            (target_id,),
        ).fetchall()
        return direct_rows, multi_rows

    has_prompt_col = _ai_approvals_has_instruction_prompt(conn)
    try:
        direct_rows, multi_rows = _run_queries(has_prompt_col)
    except sqlite3.OperationalError as exc:
        if has_prompt_col and "instruction_prompt" in str(exc):
            _invalidate_instruction_prompt_cache(conn)
            direct_rows, multi_rows = _run_queries(False)
        else:
            raise

    merged_rows: list[sqlite3.Row] = list(direct_rows)
    seen_job_ids: set[int] = {int(r["job_id"]) for r in direct_rows}

    for row in multi_rows:
        jid = int(row["job_id"])
        if jid in seen_job_ids:
            continue
        matched = False
        raw_ids_json = row["approval_asset_ids_json"]
        if raw_ids_json:
            try:
                approved_set = _parse_approved_asset_ids(int(row["approval_id"]), str(raw_ids_json))
                if target_id in approved_set:
                    matched = True
            except (ValueError, TypeError, json.JSONDecodeError):
                pass
        if not matched and row["payload_json"]:
            try:
                parsed_p = json.loads(str(row["payload_json"]))
                if isinstance(parsed_p, dict):
                    p_aid = parsed_p.get("asset_id")
                    if (p_aid is not None and int(p_aid) == target_id) or (
                        isinstance(parsed_p.get("asset_ids"), list)
                        and target_id in {int(x) for x in parsed_p["asset_ids"]}
                    ):
                        matched = True
            except (ValueError, TypeError, json.JSONDecodeError):
                pass
        if matched:
            seen_job_ids.add(jid)
            merged_rows.append(row)

    merged_rows.sort(key=lambda r: (str(r["created_at"]), int(r["job_id"])))
    rows = merged_rows

    results: list[ActiveCloudJobOut] = []
    for row in rows:
        payload: dict[str, Any] = {}
        raw_payload = row["payload_json"]
        if raw_payload:
            try:
                parsed = json.loads(str(raw_payload))
                if isinstance(parsed, dict):
                    payload = parsed
            except json.JSONDecodeError:
                payload = {}

        provider = normalize_cloud_provider(
            str(row["approval_provider"] or payload.get("provider") or "gemini")
        )
        raw_model = row["approval_model_id"] or payload.get("model_id")
        model_id = str(raw_model).strip() if raw_model else None

        raw_prompt = (
            row["approval_instruction_prompt"]
            or payload.get("instruction_prompt")
            or payload.get("instruction")
        )
        instruction_prompt = str(raw_prompt).strip() if raw_prompt and str(raw_prompt).strip() else None

        started_at: str | None = None
        if row["leased_at"] is not None:
            try:
                started_at = _format_utc(datetime.fromtimestamp(int(row["leased_at"]), tz=UTC))
            except (ValueError, TypeError, OSError):
                started_at = None

        results.append(
            ActiveCloudJobOut(
                job_id=int(row["job_id"]),
                job_type=str(row["job_type"]),
                status=str(row["status"]),
                provider=provider,
                model_id=model_id,
                instruction_prompt=instruction_prompt,
                created_at=str(row["created_at"]),
                started_at=started_at,
            )
        )
    return results


def find_duplicate_active_cloud_job(
    conn: sqlite3.Connection,
    *,
    operation_type: str,
    asset_ids: list[int],
    instruction_prompt: str | None = None,
) -> ActiveCloudJobOut | None:
    """Return an existing in-flight duplicate cloud edit job for single-photo operations, if any."""
    if operation_type not in ("cloud_edit_propose", "cloud_cleanup_nano"):
        return None
    unique_ids = list(dict.fromkeys(int(aid) for aid in asset_ids))
    if len(unique_ids) != 1:
        return None

    active_jobs = list_active_cloud_jobs_for_asset(conn, unique_ids[0])
    target_norm = normalize_instruction_prompt(instruction_prompt)
    for job in active_jobs:
        if job.job_type != operation_type:
            continue
        if operation_type == "cloud_edit_propose":
            return job
        if (
            operation_type == "cloud_cleanup_nano"
            and normalize_instruction_prompt(job.instruction_prompt) == target_norm
        ):
            return job
    return None


def get_asset_edits(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    sidecars_dir: Path | None = None,
    data_dir: Path | None = None,
) -> AssetEditsResponse:
    """Return active parametric stack, version history, AI proposals, variants, and active cloud jobs."""
    stack_rows = conn.execute(
        """
        SELECT * FROM asset_edit_stacks
        WHERE asset_id = ?
        ORDER BY version DESC
        """,
        (asset_id,),
    ).fetchall()
    history = [_row_to_edit_stack(r) for r in stack_rows]
    active_stack = next((s for s in history if s.is_active), None)
    proposals = list_edit_proposals(conn, asset_id)
    variants = list_asset_variants(conn, asset_id)
    active_cloud_jobs = list_active_cloud_jobs_for_asset(conn, asset_id)

    shadow_exists = False
    if active_stack is not None and active_stack.shadow_xmp_rel_path:
        if sidecars_dir is not None:
            shadow_exists = (sidecars_dir / active_stack.shadow_xmp_rel_path).is_file()
        else:
            shadow_exists = True

    has_original_backup = False
    original_backup_bytes: int | None = None
    original_backup_created_at: str | None = None
    if data_dir is not None:
        backup_dir = (data_dir / "replaced_originals" / str(int(asset_id))).expanduser().resolve()
        if backup_dir.is_dir():
            candidates = [
                p
                for p in backup_dir.iterdir()
                if p.is_file() and not p.name.startswith(".tmp.")
            ]
            if candidates:
                candidates.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
                st = candidates[0].stat()
                has_original_backup = True
                original_backup_bytes = int(st.st_size)
                original_backup_created_at = _format_utc(
                    datetime.fromtimestamp(st.st_mtime, tz=UTC)
                )

    return AssetEditsResponse(
        asset_id=asset_id,
        active_stack=active_stack,
        stack_history=history,
        proposals=proposals,
        variants=variants,
        shadow_xmp_exists=shadow_exists,
        active_cloud_jobs=active_cloud_jobs,
        has_original_backup=has_original_backup,
        original_backup_bytes=original_backup_bytes,
        original_backup_created_at=original_backup_created_at,
    )


def save_edit_stack(
    conn: sqlite3.Connection,
    asset_id: int,
    recipe: ParametricRecipe,
    *,
    source: str = "user",
    proposal_id: int | None = None,
    note: str | None = None,
    shadow_xmp_rel_path: str | None = None,
    xmp_content_sha256: str | None = None,
) -> EditStackOut:
    """Create a new active versioned parametric edit stack for an asset."""
    if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
        raise ValueError(f"Asset {asset_id} not found")

    prev = conn.execute(
        """
        SELECT id, version FROM asset_edit_stacks
        WHERE asset_id = ?
        ORDER BY version DESC
        LIMIT 1
        """,
        (asset_id,),
    ).fetchone()
    next_version = (int(prev["version"]) + 1) if prev is not None else 1
    parent_id = int(prev["id"]) if prev is not None else None

    conn.execute(
        "UPDATE asset_edit_stacks SET is_active = 0 WHERE asset_id = ? AND is_active = 1",
        (asset_id,),
    )
    row = conn.execute(
        """
        INSERT INTO asset_edit_stacks (
            asset_id, version, parent_version_id, base_proposal_id,
            is_active, recipe_schema_version, recipe_json,
            source, note, shadow_xmp_rel_path, xmp_content_sha256
        )
        VALUES (?, ?, ?, ?, 1, 'v1', ?, ?, ?, ?, ?)
        RETURNING *
        """,
        (
            asset_id,
            next_version,
            parent_id,
            proposal_id,
            recipe.model_dump_json(),
            source,
            note,
            shadow_xmp_rel_path,
            xmp_content_sha256,
        ),
    ).fetchone()

    conn.execute(
        """
        UPDATE assets
        SET has_parametric_edits = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (asset_id,),
    )
    return _row_to_edit_stack(row)


def update_edit_stack_shadow_xmp(
    conn: sqlite3.Connection,
    stack_id: int,
    *,
    shadow_xmp_rel_path: str,
    xmp_content_sha256: str,
) -> None:
    conn.execute(
        """
        UPDATE asset_edit_stacks
        SET shadow_xmp_rel_path = ?,
            xmp_content_sha256 = ?,
            last_exported_xmp_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (shadow_xmp_rel_path, xmp_content_sha256, stack_id),
    )


def revert_edit_stack(
    conn: sqlite3.Connection,
    asset_id: int,
    *,
    version: int | None = None,
) -> EditStackOut | None:
    """Revert to a specific stack version or deactivate all stacks to return to original."""
    if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
        raise ValueError(f"Asset {asset_id} not found")

    conn.execute(
        "UPDATE asset_edit_stacks SET is_active = 0 WHERE asset_id = ? AND is_active = 1",
        (asset_id,),
    )
    if version is None:
        conn.execute(
            """
            UPDATE assets
            SET has_parametric_edits = 0,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (asset_id,),
        )
        return None

    row = conn.execute(
        """
        UPDATE asset_edit_stacks
        SET is_active = 1
        WHERE asset_id = ? AND version = ?
        RETURNING *
        """,
        (asset_id, int(version)),
    ).fetchone()
    if row is None:
        raise ValueError(f"Edit stack version {version} not found for asset {asset_id}")

    conn.execute(
        """
        UPDATE assets
        SET has_parametric_edits = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (asset_id,),
    )
    return _row_to_edit_stack(row)


def create_edit_proposal(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    track: Literal["parametric", "generative_cleanup"],
    source: Literal["gemini", "user", "preset", "local_auto"],
    title: str,
    rationale: str | None = None,
    approval_id: int | None = None,
    model_config_id: int | None = None,
    recipe: ParametricRecipe | None = None,
    cleanup_instruction: str | None = None,
    target_bbox: dict[str, Any] | list[float] | None = None,
    generative_plan: dict[str, Any] | None = None,
) -> EditProposalOut:
    """Create a Track 1 parametric or Track 2 generative cleanup edit proposal."""
    recipe_json = recipe.model_dump_json() if recipe is not None else None
    bbox_json = json.dumps(target_bbox, separators=(",", ":")) if target_bbox is not None else None
    plan_payload = generative_plan
    if plan_payload is None and (cleanup_instruction or target_bbox is not None):
        plan_payload = {
            "instruction": cleanup_instruction,
            "target_bbox": target_bbox,
        }
    gplan_json = json.dumps(plan_payload, separators=(",", ":")) if plan_payload is not None else None

    row = conn.execute(
        """
        INSERT INTO edit_proposals (
            asset_id, track, source, model_config_id, approval_id,
            title, rationale, status, recipe_schema_version,
            recipe_json, generative_plan_json, target_bbox_json, cleanup_instruction
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', 'v1', ?, ?, ?, ?)
        RETURNING *
        """,
        (
            asset_id,
            track,
            source,
            model_config_id,
            approval_id,
            title.strip(),
            rationale,
            recipe_json,
            gplan_json,
            bbox_json,
            cleanup_instruction,
        ),
    ).fetchone()
    return _row_to_proposal(row)


def update_edit_proposal_status(
    conn: sqlite3.Connection,
    proposal_id: int,
    status: Literal["accepted", "rejected"],
) -> dict[str, Any]:
    """Accept or reject an edit proposal; accepting a parametric proposal saves an active edit stack."""
    row = conn.execute(
        """
        UPDATE edit_proposals
        SET status = ?,
            decided_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        RETURNING *
        """,
        (status, proposal_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"Edit proposal {proposal_id} not found")

    proposal = _row_to_proposal(row)
    active_stack: EditStackOut | None = None
    if status == "accepted" and proposal.track == "parametric" and proposal.recipe is not None:
        active_stack = save_edit_stack(
            conn,
            proposal.asset_id,
            proposal.recipe,
            source=proposal.source,
            proposal_id=proposal.id,
            note=proposal.title,
        )
    return {"proposal": proposal, "active_stack": active_stack}


def create_asset_variant(
    conn: sqlite3.Connection,
    *,
    asset_id: int,
    variant_type: Literal["generative_cleanup", "rendered_export", "best_take_synthesis"],
    rel_path: str,
    width: int,
    height: int,
    byte_size: int,
    sha256: str,
    fmt: Literal["png", "webp", "jpeg", "tiff"] = "png",
    proposal_id: int | None = None,
    approval_id: int | None = None,
    usage_ledger_id: int | None = None,
    model_id: str | None = None,
    prompt_text: str | None = None,
    mask_json: str | None = None,
    source_asset_ids: list[int] | None = None,
    reference_face_ids: list[int] | None = None,
    is_ai_generated: bool = True,
    status: Literal["proposed", "accepted", "rejected", "deleted"] = "accepted",
    is_active: bool = True,
) -> AssetVariantOut:
    """Register a side-by-side generative variant stored in DATA_DIR/variants/ (never modifies originals)."""
    source_asset_ids_json = (
        json.dumps([int(x) for x in source_asset_ids], separators=(",", ":"))
        if source_asset_ids
        else None
    )
    reference_face_ids_json = (
        json.dumps([int(x) for x in reference_face_ids], separators=(",", ":"))
        if reference_face_ids
        else None
    )
    row = conn.execute(
        """
        INSERT INTO asset_variants (
            asset_id, variant_type, proposal_id, approval_id, usage_ledger_id,
            model_id, instruction_prompt, prompt_text, mask_json,
            rel_path, format, width, height, byte_size, sha256, status, is_active,
            source_asset_ids_json, reference_face_ids_json, is_ai_generated
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING *
        """,
        (
            asset_id,
            variant_type,
            proposal_id,
            approval_id,
            usage_ledger_id,
            model_id,
            prompt_text,
            prompt_text,
            mask_json,
            rel_path,
            fmt,
            int(width),
            int(height),
            int(byte_size),
            sha256,
            status,
            1 if is_active else 0,
            source_asset_ids_json,
            reference_face_ids_json,
            1 if is_ai_generated else 0,
        ),
    ).fetchone()
    variant = _row_to_variant(row)

    conn.execute(
        """
        UPDATE assets
        SET has_generative_variants = 1,
            active_variant_id = CASE WHEN ? = 1 THEN ? ELSE active_variant_id END,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (1 if is_active else 0, variant.id, asset_id),
    )
    return variant


def set_active_variant(
    conn: sqlite3.Connection,
    asset_id: int,
    variant_id: int | None,
) -> AssetVariantOut | None:
    """Set (or clear) the active display variant for an asset."""
    if conn.execute("SELECT 1 FROM assets WHERE id = ?", (asset_id,)).fetchone() is None:
        raise ValueError(f"Asset {asset_id} not found")

    if variant_id is None:
        conn.execute(
            "UPDATE asset_variants SET is_active = 0 WHERE asset_id = ?",
            (asset_id,),
        )
        conn.execute(
            """
            UPDATE assets
            SET active_variant_id = NULL,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (asset_id,),
        )
        return None

    row = conn.execute(
        "SELECT * FROM asset_variants WHERE id = ? AND asset_id = ?",
        (variant_id, asset_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"Variant {variant_id} does not belong to asset {asset_id}")

    conn.execute("UPDATE asset_variants SET is_active = 0 WHERE asset_id = ?", (asset_id,))
    updated = conn.execute(
        """
        UPDATE asset_variants
        SET is_active = 1,
            status = 'accepted',
            decided_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        RETURNING *
        """,
        (variant_id,),
    ).fetchone()
    conn.execute(
        """
        UPDATE assets
        SET active_variant_id = ?,
            has_generative_variants = 1,
            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = ?
        """,
        (variant_id, asset_id),
    )
    return _row_to_variant(updated)


# ============================================================================
# 5-Layer Cloud Guardrails: Estimator, Immutable Approvals & Append-Only Ledger
# ============================================================================


def _current_month_utc(now_utc: datetime | None = None) -> str:
    return _utc_now(now_utc).strftime("%Y-%m")


def _month_utc_bounds(month_utc: str) -> tuple[str, str]:
    """Return sargable half-open UTC ISO-8601 bounds `[start, next_month_start)` for `YYYY-MM`."""
    parts = month_utc.strip().split("-")
    if len(parts) != 2:
        raise ValueError(f"Invalid month_utc format (expected YYYY-MM): {month_utc!r}")
    year = int(parts[0])
    month = int(parts[1])
    if not (1 <= month <= 12):
        raise ValueError(f"Invalid month in month_utc: {month_utc!r}")
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    return f"{year:04d}-{month:02d}-01", f"{next_year:04d}-{next_month:02d}-01"


def _get_monthly_budget_usd(conn: sqlite3.Connection) -> float:
    raw = get_setting(conn, "cloud_monthly_budget_usd", "25.0")
    try:
        return max(0.0, float(raw)) if raw is not None else 25.0
    except ValueError:
        return 25.0


def _get_monthly_spent_usd(conn: sqlite3.Connection, month_utc: str) -> float:
    month_start, month_end = _month_utc_bounds(month_utc)
    row = conn.execute(
        """
        SELECT COALESCE(SUM(estimated_cost_usd), 0.0) AS spent
        FROM ai_usage_ledger
        WHERE created_at >= ?
          AND created_at < ?
          AND status = 'succeeded'
        """,
        (month_start, month_end),
    ).fetchone()
    return round(float(row["spent"]), 6) if row is not None else 0.0


def normalize_cloud_provider(raw: str | None) -> CloudProvider:
    cleaned = (raw or "gemini").strip().lower()
    if cleaned == "openai_compat":
        return "openai_compat"
    if cleaned == "anthropic":
        return "anthropic"
    return "gemini"


def secret_name_for_provider(provider: CloudProvider) -> str:
    if provider == "openai_compat":
        return OPENAI_COMPAT_API_KEY_NAME
    if provider == "anthropic":
        return ANTHROPIC_API_KEY_NAME
    return GEMINI_API_KEY_NAME


def provider_display_name(provider: CloudProvider) -> str:
    if provider == "openai_compat":
        return "OpenAI-compatible"
    if provider == "anthropic":
        return "Anthropic"
    return "Gemini"


def get_active_cloud_provider(conn: sqlite3.Connection) -> CloudProvider:
    return normalize_cloud_provider(get_setting(conn, "cloud_provider", "gemini"))


def get_task_cloud_provider(
    conn: sqlite3.Connection,
    operation_type: str,
) -> CloudProvider:
    """Resolve default cloud provider for an operation using per-task routing with cloud_provider fallback."""
    op = (operation_type or "").strip().lower()
    if op in ("cloud_cleanup_nano", "cloud_synthesize_best"):
        return "gemini"
    if op == "cloud_vlm_tag":
        raw_tag = (get_setting(conn, "cloud_provider_tagging", "") or "").strip().lower()
        if raw_tag in ("gemini", "openai_compat", "anthropic"):
            return normalize_cloud_provider(raw_tag)
        return get_active_cloud_provider(conn)
    raw_reasoning = (get_setting(conn, "cloud_provider_reasoning", "") or "").strip().lower()
    if raw_reasoning in ("gemini", "openai_compat", "anthropic"):
        return normalize_cloud_provider(raw_reasoning)
    return get_active_cloud_provider(conn)


def get_cloud_provider_label(conn: sqlite3.Connection, provider: CloudProvider) -> str:
    if provider == "gemini":
        return "Google Gemini"
    if provider == "anthropic":
        return "Anthropic Claude"
    base_url = (
        get_setting(conn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL)
        or DEFAULT_OPENAI_COMPAT_BASE_URL
    ).strip()
    host = urlparse(base_url).netloc
    if host:
        return f"OpenAI-Compatible ({host})"
    return "OpenAI-Compatible API"


def resolve_text_pricing_per_m(
    conn: sqlite3.Connection,
    provider: CloudProvider,
    model_id: str,
) -> tuple[float, float]:
    """Return (input_usd_per_1m, output_usd_per_1m) for a cloud provider & model."""
    cleaned_model = model_id.strip()
    if provider == "anthropic":
        low = cleaned_model.lower()
        direct = _ANTHROPIC_PRICING_PER_M.get(low)
        if direct is not None:
            return direct
        for prefix in sorted(_ANTHROPIC_PRICING_PER_M, key=len, reverse=True):
            if low.startswith(prefix):
                return _ANTHROPIC_PRICING_PER_M[prefix]
        if "haiku" in low:
            return (1.00, 5.00)
        if "opus" in low:
            return (5.00, 25.00)
        return (3.00, 15.00)

    if provider == "openai_compat":
        direct = _OPENAI_COMPAT_PRICING_PER_M.get(cleaned_model)
        if direct is not None:
            return direct
        stripped = cleaned_model.removeprefix("openai/")
        if stripped in _OPENAI_COMPAT_PRICING_PER_M:
            return _OPENAI_COMPAT_PRICING_PER_M[stripped]

        raw_in = get_setting(
            conn,
            "openai_compat_input_price_per_m",
            str(DEFAULT_OPENAI_COMPAT_INPUT_PRICE_PER_M),
        )
        raw_out = get_setting(
            conn,
            "openai_compat_output_price_per_m",
            str(DEFAULT_OPENAI_COMPAT_OUTPUT_PRICE_PER_M),
        )
        try:
            in_rate = max(0.0, float(raw_in)) if raw_in is not None else DEFAULT_OPENAI_COMPAT_INPUT_PRICE_PER_M
        except ValueError:
            in_rate = DEFAULT_OPENAI_COMPAT_INPUT_PRICE_PER_M
        try:
            out_rate = max(0.0, float(raw_out)) if raw_out is not None else DEFAULT_OPENAI_COMPAT_OUTPUT_PRICE_PER_M
        except ValueError:
            out_rate = DEFAULT_OPENAI_COMPAT_OUTPUT_PRICE_PER_M
        return in_rate, out_rate

    return _TEXT_MODEL_PRICING_PER_M.get(cleaned_model, (3.00, 15.00))


def compute_cloud_text_cost_usd(
    conn: sqlite3.Connection,
    provider: CloudProvider,
    model_id: str,
    input_tokens: int,
    output_tokens: int,
) -> float:
    """Compute exact USD cost from token counts for any configured cloud provider."""
    in_rate, out_rate = resolve_text_pricing_per_m(conn, provider, model_id)
    cost = (max(0, int(input_tokens)) / 1_000_000.0) * in_rate + (
        max(0, int(output_tokens)) / 1_000_000.0
    ) * out_rate
    return round(cost, 6)


def _resolve_cloud_provider(
    conn: sqlite3.Connection,
    req: CloudEstimateRequest,
) -> CloudProvider:
    if req.provider is not None:
        return normalize_cloud_provider(req.provider)
    return get_task_cloud_provider(conn, req.operation_type)


def resolve_openai_compat_reasoning_model(conn: sqlite3.Connection) -> str:
    """Return configured OpenAI-compatible strong/reasoning model, falling back to openai_compat_model."""
    reasoning = (get_setting(conn, "openai_compat_reasoning_model") or "").strip()
    if reasoning:
        return reasoning
    return (
        get_setting(conn, "openai_compat_model") or DEFAULT_OPENAI_COMPAT_MODEL
    ).strip() or DEFAULT_OPENAI_COMPAT_MODEL


def resolve_anthropic_reasoning_model(conn: sqlite3.Connection) -> str:
    """Return configured Anthropic Claude reasoning model, falling back to anthropic_model or Sonnet."""
    reasoning = (get_setting(conn, "anthropic_reasoning_model") or "").strip()
    if reasoning:
        return reasoning
    return (
        get_setting(conn, "anthropic_model") or DEFAULT_ANTHROPIC_REASONING_MODEL
    ).strip() or DEFAULT_ANTHROPIC_REASONING_MODEL


def _resolve_cloud_model_and_tier(
    conn: sqlite3.Connection,
    req: CloudEstimateRequest,
    provider: CloudProvider,
) -> tuple[str, Literal["micro_320", "grid_640", "vlm_1024", "loupe_2560"], CloudOutputResolution]:
    if req.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best"):
        default_model = (
            get_setting(conn, "cloud_model_cleanup")
            or get_setting(conn, "cloud_model_image")
            or "gemini-nano-banana-3"
        )
        model_id = (req.model_id or default_model).strip()
        resolution: CloudOutputResolution = req.output_resolution or "4K"
        if req.proxy_tier is not None:
            tier = req.proxy_tier
        else:
            tier = "loupe_2560" if resolution in ("2K", "4K") else "vlm_1024"
        return model_id, tier, resolution

    if req.operation_type == "cloud_vlm_tag":
        if provider == "openai_compat":
            default_model = (
                get_setting(conn, "openai_compat_model") or DEFAULT_OPENAI_COMPAT_MODEL
            )
        elif provider == "anthropic":
            default_model = (
                get_setting(conn, "anthropic_model") or DEFAULT_ANTHROPIC_MODEL
            )
        else:
            default_model = get_setting(conn, "cloud_tag_model") or DEFAULT_CLOUD_TAG_MODEL
        model_id = (req.model_id or default_model).strip()
        tier = req.proxy_tier if req.proxy_tier is not None else "vlm_1024"
        return model_id, tier, "1K"

    if provider == "openai_compat":
        default_model = resolve_openai_compat_reasoning_model(conn)
    elif provider == "anthropic":
        default_model = resolve_anthropic_reasoning_model(conn)
    else:
        default_model = (
            get_setting(conn, "cloud_model_default")
            or get_setting(conn, "cloud_model_reasoning")
            or "gemini-4-neon"
        )
    model_id = (req.model_id or default_model).strip()
    if req.proxy_tier is not None:
        tier = req.proxy_tier
    elif req.operation_type == "cloud_burst_score":
        tier = "grid_640"
    elif req.operation_type in ("cloud_book_curate", "cloud_ask"):
        tier = "micro_320"
    else:
        tier = "vlm_1024"
    return model_id, tier, "1K"


def _untagged_asset_where_clause(
    conn: sqlite3.Connection,
    *,
    year_filter: int | None = None,
    collection_id: int | None = None,
) -> tuple[str, list[Any]] | None:
    """Build SQL WHERE predicates & params for active untagged photos. Returns None if empty."""
    clauses = [
        "a.status = 'active'",
        "a.media_type = 'photo'",
        "a.primary_asset_id IS NULL",
        "NOT EXISTS (SELECT 1 FROM vlm_annotations va WHERE va.asset_id = a.id AND va.is_active = 1)",
    ]
    params: list[Any] = []

    if year_filter is not None:
        clauses.append("a.captured_year = ?")
        params.append(int(year_filter))

    if collection_id is not None:
        col_row = conn.execute(
            "SELECT collection_type FROM collections WHERE id = ?",
            (int(collection_id),),
        ).fetchone()
        if col_row is None:
            return None
        if str(col_row["collection_type"]) == "smart":
            from mirrormere.db.queries.collections import get_collection_assets

            page = get_collection_assets(conn, int(collection_id), limit=MAX_BULK_TAG_BATCH_LIMIT)
            smart_ids = [item.id for item in page.items] if page is not None else []
            if not smart_ids:
                return None
            placeholders = ",".join("?" for _ in smart_ids)
            clauses.append(f"a.id IN ({placeholders})")
            params.extend(smart_ids)
        else:
            clauses.append(
                "EXISTS (SELECT 1 FROM collection_assets ca WHERE ca.collection_id = ? AND ca.asset_id = a.id)"
            )
            params.append(int(collection_id))

    return " AND ".join(clauses), params


def count_untagged_assets(
    conn: sqlite3.Connection,
    *,
    year_filter: int | None = None,
    collection_id: int | None = None,
) -> int:
    """Count active photos without a current active VLM annotation (optionally scoped)."""
    built = _untagged_asset_where_clause(
        conn, year_filter=year_filter, collection_id=collection_id
    )
    if built is None:
        return 0
    where_sql, params = built
    row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM assets a WHERE {where_sql}",
        params,
    ).fetchone()
    return int(row["cnt"]) if row is not None else 0


def select_untagged_asset_ids(
    conn: sqlite3.Connection,
    *,
    limit: int | None = DEFAULT_BULK_TAG_BATCH_LIMIT,
    year_filter: int | None = None,
    collection_id: int | None = None,
) -> tuple[int, list[int]]:
    """Return (untagged_total, newest untagged active photo IDs[:limit]); limit=None returns all."""
    built = _untagged_asset_where_clause(
        conn, year_filter=year_filter, collection_id=collection_id
    )
    if built is None:
        return 0, []
    where_sql, params = built

    total_row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM assets a WHERE {where_sql}",
        params,
    ).fetchone()
    untagged_total = int(total_row["cnt"]) if total_row is not None else 0
    if untagged_total == 0:
        return 0, []

    if limit is None:
        rows = conn.execute(
            f"""
            SELECT a.id
            FROM assets a
            WHERE {where_sql}
            ORDER BY a.captured_at_utc DESC, a.id DESC
            """,
            params,
        ).fetchall()
    else:
        clamped_limit = max(1, min(int(limit), MAX_BULK_TAG_BATCH_LIMIT))
        rows = conn.execute(
            f"""
            SELECT a.id
            FROM assets a
            WHERE {where_sql}
            ORDER BY a.captured_at_utc DESC, a.id DESC
            LIMIT ?
            """,
            [*params, clamped_limit],
        ).fetchall()
    return untagged_total, [int(r["id"]) for r in rows]


def _resolve_book_asset_ids(conn: sqlite3.Connection, book_id: int) -> list[int]:
    """Resolve candidate asset IDs for cloud_book_curate from spread slots or source collection."""
    slot_rows = conn.execute(
        """
        SELECT DISTINCT s.asset_id
        FROM photo_book_slots s
        JOIN photo_book_spreads sp ON sp.id = s.spread_id
        WHERE sp.book_id = ? AND s.asset_id IS NOT NULL
        ORDER BY sp.spread_index ASC, s.slot_index ASC
        """,
        (book_id,),
    ).fetchall()
    ids = [int(r["asset_id"]) for r in slot_rows]
    if ids:
        return ids

    book = conn.execute(
        "SELECT collection_id FROM photo_books WHERE id = ?", (book_id,)
    ).fetchone()
    if book is not None and book["collection_id"] is not None:
        from mirrormere.db.queries.collections import get_collection_assets

        col_page = get_collection_assets(
            conn, int(book["collection_id"]), limit=MAX_CLOUD_BOOK_CURATE_CANDIDATES
        )
        if col_page is not None:
            return [item.id for item in col_page.items]
    return []


def _approval_ttl(operation_type: str, asset_count: int) -> timedelta:
    """Return approval expiry TTL; large bulk tagging runs (>1,000 photos) get 14 days."""
    if operation_type == "cloud_vlm_tag":
        if asset_count > LARGE_BULK_TAG_ASSET_THRESHOLD:
            return timedelta(hours=LARGE_BULK_TAG_APPROVAL_TTL_HOURS)
        return timedelta(hours=BULK_TAG_APPROVAL_TTL_HOURS)
    return timedelta(minutes=APPROVAL_TTL_MINUTES)


def _resolve_bulk_tag_target_ids(
    conn: sqlite3.Connection,
    req: CloudEstimateRequest,
) -> tuple[int, list[int]]:
    """Resolve full list of target asset IDs for a `cloud_vlm_tag` approval on the server."""
    if req.asset_ids:
        unique_ids = list(dict.fromkeys(int(aid) for aid in req.asset_ids))
        untagged_total = count_untagged_assets(
            conn,
            year_filter=req.year_filter,
            collection_id=req.collection_id,
        )
        return untagged_total, unique_ids

    limit: int | None = (
        None
        if req.all_remaining
        else (
            int(req.batch_limit)
            if req.batch_limit is not None
            else DEFAULT_BULK_TAG_BATCH_LIMIT
        )
    )
    return select_untagged_asset_ids(
        conn,
        limit=limit,
        year_filter=req.year_filter,
        collection_id=req.collection_id,
    )


def estimate_cloud_operation(
    conn: sqlite3.Connection,
    req: CloudEstimateRequest,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
    now_utc: datetime | None = None,
    include_asset_ids: bool = True,
    asset_count_override: int | None = None,
) -> CloudEstimateResponse:
    """100% local deterministic pre-flight token, payload, budget, and privacy estimator."""
    provider = _resolve_cloud_provider(conn, req)
    provider_label = get_cloud_provider_label(conn, provider)
    untagged_total = 0

    raw_ids = list(req.asset_ids)
    unique_ids: list[int] = []
    asset_count = 0

    if req.operation_type == "cloud_vlm_tag":
        if asset_count_override is not None:
            asset_count = max(0, int(asset_count_override))
            unique_ids = list(dict.fromkeys(int(aid) for aid in raw_ids)) if include_asset_ids else []
            untagged_total = count_untagged_assets(
                conn,
                year_filter=req.year_filter,
                collection_id=req.collection_id,
            )
        elif not raw_ids:
            untagged_total = count_untagged_assets(
                conn,
                year_filter=req.year_filter,
                collection_id=req.collection_id,
            )
            if req.all_remaining:
                target_count = untagged_total
            else:
                requested_limit = (
                    int(req.batch_limit)
                    if req.batch_limit is not None
                    else DEFAULT_BULK_TAG_BATCH_LIMIT
                )
                clamped_limit = max(1, min(requested_limit, MAX_BULK_TAG_BATCH_LIMIT))
                target_count = min(untagged_total, clamped_limit)

            # Keep HTTP estimate payloads lightweight for large batches (>1,000 photos):
            # only materialize and return asset_ids for small batches; approve resolves on server.
            if include_asset_ids and 0 < target_count <= ESTIMATE_MAX_RETURNED_ASSET_IDS:
                _, fetched_ids = select_untagged_asset_ids(
                    conn,
                    limit=target_count,
                    year_filter=req.year_filter,
                    collection_id=req.collection_id,
                )
                unique_ids = list(dict.fromkeys(int(aid) for aid in fetched_ids))
                asset_count = len(unique_ids)
            else:
                unique_ids = []
                asset_count = target_count
        else:
            unique_ids = list(dict.fromkeys(int(aid) for aid in raw_ids))
            asset_count = len(unique_ids)
            untagged_total = count_untagged_assets(
                conn,
                year_filter=req.year_filter,
                collection_id=req.collection_id,
            )
    else:
        if req.operation_type == "cloud_book_curate":
            if not raw_ids and req.book_id is not None:
                raw_ids = _resolve_book_asset_ids(conn, req.book_id)
            elif not raw_ids and req.collection_id is not None:
                from mirrormere.db.queries.collections import get_collection_assets

                col_page = get_collection_assets(
                    conn, int(req.collection_id), limit=MAX_CLOUD_BOOK_CURATE_CANDIDATES
                )
                if col_page is not None:
                    raw_ids = [item.id for item in col_page.items]
            unique_ids = list(dict.fromkeys(int(aid) for aid in raw_ids))
            if len(unique_ids) > MAX_CLOUD_BOOK_CURATE_CANDIDATES:
                from mirrormere.worker.handlers.print_curator import prefilter_book_candidate_ids

                unique_ids = prefilter_book_candidate_ids(
                    conn,
                    unique_ids,
                    prompt=req.instruction or "",
                    max_candidates=MAX_CLOUD_BOOK_CURATE_CANDIDATES,
                )
        else:
            unique_ids = list(dict.fromkeys(int(aid) for aid in raw_ids))
        asset_count = len(unique_ids)

    if not asset_count and req.operation_type not in ("cloud_ask", "cloud_vlm_tag"):
        raise ValueError("asset_ids must contain at least one asset ID")

    if req.operation_type == "cloud_synthesize_best":
        if not (2 <= len(unique_ids) <= 6):
            raise CloudGuardrailError(
                "CLOUD_SYNTHESIS_FRAME_LIMIT",
                "Best Take synthesis requires between 2 and 6 source photos.",
            )
        if req.base_asset_id is not None and int(req.base_asset_id) not in unique_ids:
            raise ValueError("base_asset_id must be one of asset_ids")

    model_id, tier, resolution = _resolve_cloud_model_and_tier(conn, req, provider)
    max_edge, mb_per_img, img_tokens_per_img = _PROXY_TIER_SPECS[tier]
    if max_edge > MAX_CLOUD_PROXY_LONG_EDGE:
        max_edge = MAX_CLOUD_PROXY_LONG_EDGE

    likeness_references: list[LikenessReferenceOut] = []
    if req.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best") and req.attach_likeness_refs:
        if req.reference_face_ids is not None:
            likeness_references = resolve_likeness_references_by_face_ids(
                conn, req.reference_face_ids
            )
        else:
            likeness_references = select_likeness_references(conn, unique_ids)

    ref_crop_count = len(likeness_references)
    instruction_tokens = max(0, len((req.instruction or "").split()) * 2)
    if req.operation_type == "cloud_ask":
        est_input_tokens = 1200 + instruction_tokens + asset_count * 120
        est_output_tokens = 900
    elif req.operation_type == "cloud_vlm_tag":
        est_input_tokens = asset_count * (250 + img_tokens_per_img)
        est_output_tokens = asset_count * 280
    else:
        prompt_overhead = 350 + instruction_tokens
        est_input_tokens = (
            prompt_overhead + asset_count * img_tokens_per_img + ref_crop_count * 258
        )

        if req.operation_type == "cloud_cleanup_nano":
            est_output_tokens = 250
        elif req.operation_type == "cloud_synthesize_best":
            est_output_tokens = 300
        elif req.operation_type == "cloud_book_curate":
            est_output_tokens = 1800
        elif req.operation_type == "cloud_burst_score":
            est_output_tokens = 350 + asset_count * 40
        else:
            est_output_tokens = 650

    in_rate, out_rate = resolve_text_pricing_per_m(conn, provider, model_id)
    text_cost = (est_input_tokens / 1_000_000.0) * in_rate + (
        est_output_tokens / 1_000_000.0
    ) * out_rate

    image_cost = 0.0
    if req.operation_type == "cloud_cleanup_nano":
        img_table = _IMAGE_GEN_PRICING_PER_IMAGE.get(
            model_id, _IMAGE_GEN_PRICING_PER_IMAGE["gemini-nano-banana-3"]
        )
        image_cost = img_table[resolution] * asset_count
        pricing_note = (
            f"{model_id} @ {resolution} (${img_table[resolution]:.4f}/image + "
            f"${in_rate:.2f}/1M in, ${out_rate:.2f}/1M out)"
        )
    elif req.operation_type == "cloud_synthesize_best":
        img_table = _IMAGE_GEN_PRICING_PER_IMAGE.get(
            model_id, _IMAGE_GEN_PRICING_PER_IMAGE["gemini-nano-banana-3"]
        )
        image_cost = img_table[resolution]
        pricing_note = (
            f"{model_id} @ {resolution} (${img_table[resolution]:.4f}/synthesized photo + "
            f"{asset_count} EXIF-stripped input frames @ ${in_rate:.2f}/1M in)"
        )
    elif req.operation_type == "cloud_ask":
        pricing_note = (
            f"{provider_label} · {model_id} text+metadata only "
            f"(${in_rate:.2f}/1M input, ${out_rate:.2f}/1M output)"
        )
    elif req.operation_type == "cloud_vlm_tag":
        pricing_note = (
            f"{provider_label} · {model_id} bulk photo tagging "
            f"(${in_rate:.2f}/1M input, ${out_rate:.2f}/1M output)"
        )
    else:
        pricing_note = (
            f"{provider_label} · {model_id} (${in_rate:.2f}/1M input, ${out_rate:.2f}/1M output)"
        )

    estimated_cost_usd = round(text_cost + image_cost, 6)
    if req.operation_type == "cloud_ask":
        estimated_payload_mb = round(
            max(0.004, 0.002 + asset_count * 0.001 + len((req.instruction or "").encode("utf-8")) / 1_000_000.0),
            4,
        )
    else:
        estimated_payload_mb = round(asset_count * mb_per_img + ref_crop_count * 0.015, 3)

    month = _current_month_utc(now_utc)
    monthly_spent = _get_monthly_spent_usd(conn, month)
    monthly_budget = _get_monthly_budget_usd(conn)
    remaining = round(max(0.0, monthly_budget - monthly_spent), 6)
    would_exceed = (monthly_spent + estimated_cost_usd) > (monthly_budget + 1e-9)

    offline = is_offline_mode(conn)
    secret_name = secret_name_for_provider(provider)
    key_status = get_secret_status(secret_name, data_dir=data_dir, use_keyring=use_keyring)

    return CloudEstimateResponse(
        operation_type=req.operation_type,
        provider=provider,
        provider_label=provider_label,
        model_id=model_id,
        asset_count=asset_count,
        asset_ids=unique_ids,
        untagged_total=untagged_total,
        proxy_tier=tier,
        max_proxy_long_edge=max_edge,
        estimated_payload_mb=estimated_payload_mb,
        estimated_input_tokens=est_input_tokens,
        estimated_output_tokens=est_output_tokens,
        estimated_cost_usd=estimated_cost_usd,
        monthly_spent_usd=monthly_spent,
        monthly_budget_usd=monthly_budget,
        remaining_budget_usd=remaining,
        would_exceed_budget=would_exceed,
        offline_mode=offline,
        api_key_configured=key_status.configured,
        exif_stripped=True,
        pricing_note=pricing_note,
        likeness_references=likeness_references,
    )


def _validate_approval_preconditions(
    req: CloudApproveRequest,
    est: CloudEstimateResponse,
) -> float:
    """Enforce all 5 pre-flight guardrails and compute approval max_budget_usd."""
    if not req.user_confirmed:
        raise CloudGuardrailError(
            "CLOUD_NOT_CONFIRMED",
            "Explicit user confirmation is required before invoking any cloud AI operation.",
        )

    if req.operation_type == "cloud_vlm_tag" and est.asset_count == 0:
        raise ValueError("No untagged active photos available for cloud tagging")

    if (
        req.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best")
        and est.provider != "gemini"
    ):
        raise CloudGuardrailError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            "Generative image cleanup and Best Take synthesis require Google Gemini (Nano Banana 3).",
        )

    if est.offline_mode:
        raise CloudGuardrailError(
            "CLOUD_OFFLINE",
            "Global Offline Mode is enabled; all cloud AI operations are blocked.",
        )
    if not est.api_key_configured:
        missing_label = provider_display_name(est.provider)
        raise CloudGuardrailError(
            "CLOUD_API_KEY_MISSING",
            f"{missing_label} API key is not configured in Settings -> Cloud AI.",
        )
    if est.max_proxy_long_edge > MAX_CLOUD_PROXY_LONG_EDGE:
        raise CloudGuardrailError(
            "CLOUD_PROXY_CAP_EXCEEDED",
            f"Requested proxy edge {est.max_proxy_long_edge}px exceeds hard cap {MAX_CLOUD_PROXY_LONG_EDGE}px.",
        )
    if est.would_exceed_budget:
        raise CloudGuardrailError(
            "CLOUD_BUDGET_EXCEEDED",
            f"Estimated cost ${est.estimated_cost_usd:.4f} exceeds remaining monthly budget "
            f"${est.remaining_budget_usd:.4f} (${est.monthly_spent_usd:.4f} / ${est.monthly_budget_usd:.2f}).",
        )

    max_budget = (
        float(req.max_budget_usd)
        if req.max_budget_usd is not None
        else max(est.estimated_cost_usd, round(est.estimated_cost_usd * 1.5, 6))
    )
    if max_budget < est.estimated_cost_usd:
        raise CloudGuardrailError(
            "CLOUD_BUDGET_EXCEEDED",
            f"Approval max_budget_usd (${max_budget:.4f}) is below estimated cost (${est.estimated_cost_usd:.4f}).",
        )
    return max_budget


def _insert_ai_approval_row(
    conn: sqlite3.Connection,
    *,
    req: CloudApproveRequest,
    est: CloudEstimateResponse,
    approved_asset_ids: list[int],
    max_budget: float,
    approved_at: str,
    expires_at: str,
) -> int:
    """Insert an immutable row into `ai_approvals` and return its approval_id."""
    asset_count = len(approved_asset_ids) if req.operation_type != "cloud_ask" else est.asset_count
    if req.operation_type == "cloud_burst_score":
        scope_type = "burst"
    elif req.operation_type == "cloud_book_curate":
        scope_type = "book"
    elif req.operation_type == "cloud_ask":
        scope_type = "query"
    elif asset_count == 1:
        scope_type = "asset"
    else:
        scope_type = "batch"

    effective_instruction = (req.instruction_prompt or req.instruction or "").strip() or None
    ids_json = json.dumps(approved_asset_ids, separators=(",", ":"))
    if _ai_approvals_has_instruction_prompt(conn):
        approval_row = conn.execute(
            """
            INSERT INTO ai_approvals (
                scope_type, operation_type, provider, model_id,
                proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                estimated_input_tokens, estimated_output_tokens,
                estimated_cost_usd, max_budget_usd,
                instruction_prompt,
                status, approved_at, expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', ?, ?)
            RETURNING id
            """,
            (
                scope_type,
                req.operation_type,
                est.provider,
                est.model_id,
                est.proxy_tier,
                est.max_proxy_long_edge,
                asset_count,
                ids_json,
                est.estimated_input_tokens,
                est.estimated_output_tokens,
                est.estimated_cost_usd,
                max_budget,
                effective_instruction,
                approved_at,
                expires_at,
            ),
        ).fetchone()
    else:
        approval_row = conn.execute(
            """
            INSERT INTO ai_approvals (
                scope_type, operation_type, provider, model_id,
                proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                estimated_input_tokens, estimated_output_tokens,
                estimated_cost_usd, max_budget_usd,
                status, approved_at, expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', ?, ?)
            RETURNING id
            """,
            (
                scope_type,
                req.operation_type,
                est.provider,
                est.model_id,
                est.proxy_tier,
                est.max_proxy_long_edge,
                asset_count,
                ids_json,
                est.estimated_input_tokens,
                est.estimated_output_tokens,
                est.estimated_cost_usd,
                max_budget,
                approved_at,
                expires_at,
            ),
        ).fetchone()
    return int(approval_row["id"])


def _has_other_queued_cloud_vlm_jobs(conn: sqlite3.Connection, approval_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM jobs
        WHERE lane = 'cloud_optin'
          AND job_type = 'cloud_vlm_tag'
          AND status = 'queued'
          AND (approval_id IS NULL OR approval_id != ?)
        LIMIT 1
        """,
        (approval_id,),
    ).fetchone()
    return row is not None


def _cancel_superseded_cloud_vlm_jobs(
    conn: sqlite3.Connection,
    approval_id: int,
    asset_ids: list[int],
) -> None:
    """Cancel older stale queued cloud_vlm_tag jobs for overlapping assets (no-op if none queued)."""
    if not asset_ids or not _has_other_queued_cloud_vlm_jobs(conn, approval_id):
        return
    for chunk_start in range(0, len(asset_ids), 500):
        chunk = asset_ids[chunk_start : chunk_start + 500]
        placeholders = ",".join("?" for _ in chunk)
        conn.execute(
            f"""
            UPDATE jobs
            SET status = 'cancelled',
                worker_id = NULL,
                leased_at = NULL,
                lease_expires_at = NULL,
                error_code = 'SUPERSEDED_BY_NEWER_BATCH',
                last_error = 'Cancelled because asset was included in a newer Cloud AI tagging batch',
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE lane = 'cloud_optin'
              AND job_type = 'cloud_vlm_tag'
              AND status = 'queued'
              AND (approval_id IS NULL OR approval_id != ?)
              AND asset_id IN ({placeholders})
            """,
            [approval_id, *chunk],
        )


def _bulk_insert_cloud_vlm_tag_jobs(
    conn: sqlite3.Connection,
    *,
    approval_id: int,
    asset_ids: list[int],
    provider: CloudProvider,
    model_id: str,
    proxy_tier: str,
    max_proxy_long_edge: int,
    openai_base_url: str | None = None,
) -> None:
    """Fast batch `executemany` insert for `cloud_vlm_tag` jobs belonging to a fresh approval_id."""
    if not asset_ids:
        return
    base_fields: dict[str, Any] = {
        "approval_id": approval_id,
        "provider": provider,
        "model_id": model_id,
        "proxy_tier": proxy_tier,
        "max_proxy_long_edge": max_proxy_long_edge,
    }
    if openai_base_url is not None:
        base_fields["base_url"] = openai_base_url
    # Serialize the static tail once and build per-asset JSON payloads rapidly
    tail_json = json.dumps(base_fields, separators=(",", ":"))[1:]  # drop leading '{'
    rows = [
        (
            aid,
            approval_id,
            f"cloud_vlm_tag:{aid}:approval_{approval_id}",
            f'{{"asset_id":{aid},"asset_ids":[{aid}],{tail_json}',
        )
        for aid in asset_ids
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO jobs (
            lane, job_type, priority, asset_id, approval_id,
            dedupe_key, payload_json, status, max_attempts, run_after
        )
        VALUES ('cloud_optin', 'cloud_vlm_tag', 60, ?, ?, ?, ?, 'queued', 2, 0)
        """,
        rows,
    )


def create_cloud_approval_and_job(
    conn: sqlite3.Connection,
    req: CloudApproveRequest,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
    now_utc: datetime | None = None,
) -> CloudApprovalOut:
    """Enforce all pre-flight cloud guardrails, write immutable ai_approvals, and enqueue cloud_optin job."""
    if not req.user_confirmed:
        raise CloudGuardrailError(
            "CLOUD_NOT_CONFIRMED",
            "Explicit user confirmation is required before invoking any cloud AI operation.",
        )

    approved_asset_ids: list[int]
    if req.operation_type == "cloud_vlm_tag":
        _, approved_asset_ids = _resolve_bulk_tag_target_ids(conn, req)
        est = estimate_cloud_operation(
            conn,
            req,
            data_dir=data_dir,
            use_keyring=use_keyring,
            now_utc=now_utc,
            include_asset_ids=False,
            asset_count_override=len(approved_asset_ids),
        )
    else:
        est = estimate_cloud_operation(
            conn, req, data_dir=data_dir, use_keyring=use_keyring, now_utc=now_utc
        )
        approved_asset_ids = list(est.asset_ids)

    max_budget = _validate_approval_preconditions(req, est)

    now = _utc_now(now_utc)
    approved_at = _format_utc(now)
    ttl = _approval_ttl(req.operation_type, est.asset_count)
    expires_at = _format_utc(now + ttl)

    approval_id = _insert_ai_approval_row(
        conn,
        req=req,
        est=est,
        approved_asset_ids=approved_asset_ids,
        max_budget=max_budget,
        approved_at=approved_at,
        expires_at=expires_at,
    )

    openai_base_url: str | None = None
    if est.provider == "openai_compat":
        openai_base_url = (
            get_setting(conn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL)
            or DEFAULT_OPENAI_COMPAT_BASE_URL
        ).strip()

    if req.operation_type == "cloud_vlm_tag":
        _cancel_superseded_cloud_vlm_jobs(conn, approval_id, approved_asset_ids)
        for chunk_start in range(0, len(approved_asset_ids), BULK_ENQUEUE_TX_CHUNK_SIZE):
            chunk = approved_asset_ids[chunk_start : chunk_start + BULK_ENQUEUE_TX_CHUNK_SIZE]
            _bulk_insert_cloud_vlm_tag_jobs(
                conn,
                approval_id=approval_id,
                asset_ids=chunk,
                provider=est.provider,
                model_id=est.model_id,
                proxy_tier=est.proxy_tier,
                max_proxy_long_edge=est.max_proxy_long_edge,
                openai_base_url=openai_base_url,
            )

        first_row = conn.execute(
            "SELECT id FROM jobs WHERE approval_id = ? ORDER BY id ASC LIMIT 1",
            (approval_id,),
        ).fetchone()
        first_job_id = int(first_row["id"]) if first_row is not None else 0

        return CloudApprovalOut(
            approval_id=approval_id,
            job_id=first_job_id,
            provider=est.provider,
            enqueued_count=len(approved_asset_ids),
            status="approved",
            expires_at=expires_at,
            estimated_cost_usd=est.estimated_cost_usd,
            model_id=est.model_id,
            proxy_tier=est.proxy_tier,
            max_proxy_long_edge=est.max_proxy_long_edge,
        )

    effective_instruction = (req.instruction_prompt or req.instruction or "").strip() or None
    payload: dict[str, Any] = {
        "approval_id": approval_id,
        "asset_ids": approved_asset_ids,
        "provider": est.provider,
        "model_id": est.model_id,
        "proxy_tier": est.proxy_tier,
        "max_proxy_long_edge": est.max_proxy_long_edge,
    }
    if openai_base_url is not None:
        payload["base_url"] = openai_base_url
    if req.burst_group_id is not None:
        payload["burst_group_id"] = req.burst_group_id
    if req.book_id is not None:
        payload["book_id"] = req.book_id
        payload["pseudonymize_people"] = bool(req.pseudonymize_people)
    if req.operation_type == "cloud_synthesize_best":
        base_id = int(req.base_asset_id) if req.base_asset_id is not None else approved_asset_ids[0]
        payload["base_asset_id"] = base_id
        payload["output_resolution"] = req.output_resolution or "4K"
    elif req.operation_type == "cloud_cleanup_nano":
        payload["output_resolution"] = req.output_resolution or "4K"
    elif req.output_resolution is not None:
        payload["output_resolution"] = req.output_resolution
    if effective_instruction:
        payload["instruction"] = effective_instruction
        payload["instruction_prompt"] = effective_instruction
    if req.proposal_id is not None:
        payload["proposal_id"] = req.proposal_id
    if req.operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best"):
        payload["attach_likeness_refs"] = bool(req.attach_likeness_refs)
        payload["reference_face_ids"] = [ref.face_id for ref in est.likeness_references]

    job_asset_id: int | None
    if req.operation_type == "cloud_synthesize_best":
        job_asset_id = int(payload["base_asset_id"])
    elif est.asset_count == 1:
        job_asset_id = approved_asset_ids[0]
    else:
        job_asset_id = None

    job_id, _ = enqueue_job(
        conn,
        lane="cloud_optin",
        job_type=req.operation_type,
        dedupe_key=f"{req.operation_type}:approval_{approval_id}",
        priority=50,
        asset_id=job_asset_id,
        approval_id=approval_id,
        payload=payload,
        max_attempts=2,
    )

    return CloudApprovalOut(
        approval_id=approval_id,
        job_id=job_id,
        provider=est.provider,
        enqueued_count=1,
        status="approved",
        expires_at=expires_at,
        estimated_cost_usd=est.estimated_cost_usd,
        model_id=est.model_id,
        proxy_tier=est.proxy_tier,
        max_proxy_long_edge=est.max_proxy_long_edge,
    )


def create_cloud_approval_and_jobs_chunked(
    db: Database,
    req: CloudApproveRequest,
    *,
    data_dir: Path | None = None,
    use_keyring: bool = True,
    now_utc: datetime | None = None,
    chunk_size: int = BULK_ENQUEUE_TX_CHUNK_SIZE,
) -> CloudApprovalOut:
    """Create a cloud approval and enqueue bulk `cloud_vlm_tag` jobs across chunked `write_tx()` calls.

    Keeps each SQLite write transaction short (~2,500 rows via `executemany`) so 100k+ photo
    bulk approvals complete in ~1s without starving interactive UI reads/writes or heartbeats.
    """
    if req.operation_type != "cloud_vlm_tag":
        with db.write_tx() as conn:
            return create_cloud_approval_and_job(
                conn, req, data_dir=data_dir, use_keyring=use_keyring, now_utc=now_utc
            )

    if not req.user_confirmed:
        raise CloudGuardrailError(
            "CLOUD_NOT_CONFIRMED",
            "Explicit user confirmation is required before invoking any cloud AI operation.",
        )

    effective_chunk = max(100, int(chunk_size))

    # Step 1: Resolve candidate untagged photo IDs on a read connection (no write lock held)
    with db.read_conn() as rconn:
        _, approved_asset_ids = _resolve_bulk_tag_target_ids(rconn, req)
        if not approved_asset_ids:
            raise ValueError("No untagged active photos available for cloud tagging")
        est_preview = estimate_cloud_operation(
            rconn,
            req,
            data_dir=data_dir,
            use_keyring=use_keyring,
            now_utc=now_utc,
            include_asset_ids=False,
            asset_count_override=len(approved_asset_ids),
        )
        _validate_approval_preconditions(req, est_preview)

    # Step 2: First short write_tx() re-verifies live guardrails, creates ai_approvals, and inserts chunk 0
    first_chunk = approved_asset_ids[:effective_chunk]
    remaining_ids = approved_asset_ids[effective_chunk:]

    with db.write_tx() as conn:
        est = estimate_cloud_operation(
            conn,
            req,
            data_dir=data_dir,
            use_keyring=use_keyring,
            now_utc=now_utc,
            include_asset_ids=False,
            asset_count_override=len(approved_asset_ids),
        )
        max_budget = _validate_approval_preconditions(req, est)

        now = _utc_now(now_utc)
        approved_at = _format_utc(now)
        ttl = _approval_ttl(req.operation_type, est.asset_count)
        expires_at = _format_utc(now + ttl)

        approval_id = _insert_ai_approval_row(
            conn,
            req=req,
            est=est,
            approved_asset_ids=approved_asset_ids,
            max_budget=max_budget,
            approved_at=approved_at,
            expires_at=expires_at,
        )

        openai_base_url: str | None = None
        if est.provider == "openai_compat":
            openai_base_url = (
                get_setting(conn, "openai_compat_base_url", DEFAULT_OPENAI_COMPAT_BASE_URL)
                or DEFAULT_OPENAI_COMPAT_BASE_URL
            ).strip()

        _cancel_superseded_cloud_vlm_jobs(conn, approval_id, first_chunk)
        _bulk_insert_cloud_vlm_tag_jobs(
            conn,
            approval_id=approval_id,
            asset_ids=first_chunk,
            provider=est.provider,
            model_id=est.model_id,
            proxy_tier=est.proxy_tier,
            max_proxy_long_edge=est.max_proxy_long_edge,
            openai_base_url=openai_base_url,
        )
        first_row = conn.execute(
            "SELECT id FROM jobs WHERE approval_id = ? ORDER BY id ASC LIMIT 1",
            (approval_id,),
        ).fetchone()
        first_job_id = int(first_row["id"]) if first_row is not None else 0

    # Step 3: Enqueue remaining chunks in separate short write_tx() batches
    for chunk_start in range(0, len(remaining_ids), effective_chunk):
        chunk = remaining_ids[chunk_start : chunk_start + effective_chunk]
        with db.write_tx() as conn:
            _cancel_superseded_cloud_vlm_jobs(conn, approval_id, chunk)
            _bulk_insert_cloud_vlm_tag_jobs(
                conn,
                approval_id=approval_id,
                asset_ids=chunk,
                provider=est.provider,
                model_id=est.model_id,
                proxy_tier=est.proxy_tier,
                max_proxy_long_edge=est.max_proxy_long_edge,
                openai_base_url=openai_base_url,
            )

    return CloudApprovalOut(
        approval_id=approval_id,
        job_id=first_job_id,
        provider=est.provider,
        enqueued_count=len(approved_asset_ids),
        status="approved",
        expires_at=expires_at,
        estimated_cost_usd=est.estimated_cost_usd,
        model_id=est.model_id,
        proxy_tier=est.proxy_tier,
        max_proxy_long_edge=est.max_proxy_long_edge,
    )


def _parse_approved_asset_ids(approval_id: int, raw_json: str) -> frozenset[int]:
    """Parse `asset_ids_json` into a frozenset, using a CRC32-verified LRU cache for huge batches."""
    if len(raw_json) < _LARGE_APPROVAL_JSON_CACHE_MIN_BYTES:
        return frozenset(int(x) for x in json.loads(raw_json))

    cache_key = (int(approval_id), len(raw_json), zlib.crc32(raw_json.encode("utf-8")))
    with _LARGE_APPROVAL_IDS_CACHE_LOCK:
        cached = _LARGE_APPROVAL_IDS_CACHE.get(cache_key)
        if cached is not None:
            _LARGE_APPROVAL_IDS_CACHE.move_to_end(cache_key)
            return cached

    parsed = frozenset(int(x) for x in json.loads(raw_json))
    with _LARGE_APPROVAL_IDS_CACHE_LOCK:
        _LARGE_APPROVAL_IDS_CACHE[cache_key] = parsed
        _LARGE_APPROVAL_IDS_CACHE.move_to_end(cache_key)
        while len(_LARGE_APPROVAL_IDS_CACHE) > _LARGE_APPROVAL_IDS_CACHE_MAX_ENTRIES:
            _LARGE_APPROVAL_IDS_CACHE.popitem(last=False)
    return parsed


def validate_cloud_approval(
    conn: sqlite3.Connection,
    approval_id: int | None,
    asset_ids: list[int],
    *,
    now_utc: datetime | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Worker-side pre-execution validator checking offline mode, expiry, allowlist, and live budget."""
    if is_offline_mode(conn):
        return False, "blocked_offline", None

    if approval_id is None:
        return False, "blocked_unapproved", None

    row = conn.execute("SELECT * FROM ai_approvals WHERE id = ?", (approval_id,)).fetchone()
    if row is None:
        return False, "blocked_unapproved", None

    approval = dict(row)
    if approval["status"] != "approved":
        return False, "blocked_unapproved", approval

    now = _utc_now(now_utc)
    now_iso = _format_utc(now)
    expires_at = approval.get("expires_at")
    if expires_at is not None and str(expires_at) <= now_iso:
        conn.execute("UPDATE ai_approvals SET status = 'expired' WHERE id = ?", (approval_id,))
        return False, "blocked_unapproved", approval

    if int(approval["max_proxy_long_edge"]) > MAX_CLOUD_PROXY_LONG_EDGE:
        return False, "blocked_unapproved", approval

    try:
        approved_ids = _parse_approved_asset_ids(int(approval_id), str(approval["asset_ids_json"]))
    except (ValueError, json.JSONDecodeError):
        return False, "blocked_unapproved", approval

    requested_ids = {int(x) for x in asset_ids}
    if approval.get("operation_type") == "cloud_ask":
        if approved_ids and not requested_ids.issubset(approved_ids):
            return False, "blocked_unapproved", approval
    elif not requested_ids or not requested_ids.issubset(approved_ids):
        return False, "blocked_unapproved", approval

    month = _current_month_utc(now)
    monthly_spent = _get_monthly_spent_usd(conn, month)
    monthly_budget = _get_monthly_budget_usd(conn)
    est_cost = float(approval["estimated_cost_usd"])
    total_approved_assets = max(1, int(approval["asset_count"]))
    if approval.get("operation_type") == "cloud_vlm_tag" and total_approved_assets > 1:
        per_call_cost = est_cost * (len(requested_ids) / total_approved_assets)
    else:
        per_call_cost = est_cost
    if (monthly_spent + per_call_cost) > (monthly_budget + 1e-9):
        return False, "blocked_budget", approval

    return True, None, approval


def mark_approval_consumed(conn: sqlite3.Connection, approval_id: int) -> None:
    conn.execute(
        "UPDATE ai_approvals SET status = 'consumed' WHERE id = ? AND status = 'approved'",
        (approval_id,),
    )


def record_ai_usage(
    conn: sqlite3.Connection,
    *,
    approval_id: int | None,
    provider: str,
    model_id: str,
    operation_type: str,
    status: CloudLedgerStatus,
    estimated_cost_usd: float = 0.0,
    asset_id: int | None = None,
    job_id: int | None = None,
    proxy_width: int | None = None,
    proxy_height: int | None = None,
    proxy_bytes: int | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    image_tokens: int = 0,
    latency_ms: int | None = None,
    http_status: int | None = None,
    error_message: str | None = None,
) -> int:
    """Append an immutable entry to ai_usage_ledger (UPDATE/DELETE blocked by DB triggers)."""
    cur = conn.execute(
        """
        INSERT INTO ai_usage_ledger (
            approval_id, asset_id, job_id, provider, model_id, operation_type,
            proxy_width, proxy_height, proxy_bytes,
            input_tokens, output_tokens, image_tokens,
            estimated_cost_usd, latency_ms, http_status, status, error_message
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            approval_id,
            asset_id,
            job_id,
            provider,
            model_id,
            operation_type,
            proxy_width,
            proxy_height,
            proxy_bytes,
            int(input_tokens),
            int(output_tokens),
            int(image_tokens),
            max(0.0, float(estimated_cost_usd)),
            latency_ms,
            http_status,
            status,
            error_message,
        ),
    )
    return int(cur.fetchone()["id"])


def get_cloud_spend_summary(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
    month_utc: str | None = None,
) -> CloudSpendSummaryResponse:
    """Return current-month cloud spend vs budget and recent append-only ledger rows."""
    month = month_utc if month_utc else _current_month_utc()
    month_start, month_end = _month_utc_bounds(month)
    monthly_spent = _get_monthly_spent_usd(conn, month)
    monthly_budget = _get_monthly_budget_usd(conn)

    counts = conn.execute(
        """
        SELECT
            COUNT(*) AS total_calls,
            COALESCE(SUM(CASE WHEN status IN ('blocked_offline', 'blocked_budget', 'blocked_unapproved') THEN 1 ELSE 0 END), 0) AS blocked_calls
        FROM ai_usage_ledger
        WHERE created_at >= ?
          AND created_at < ?
        """,
        (month_start, month_end),
    ).fetchone()

    clamped_limit = max(1, min(int(limit), 500))
    rows = conn.execute(
        """
        SELECT * FROM ai_usage_ledger
        ORDER BY id DESC
        LIMIT ?
        """,
        (clamped_limit,),
    ).fetchall()
    entries = [
        CloudLedgerEntryOut(
            id=int(r["id"]),
            approval_id=int(r["approval_id"]) if r["approval_id"] is not None else None,
            asset_id=int(r["asset_id"]) if r["asset_id"] is not None else None,
            job_id=int(r["job_id"]) if r["job_id"] is not None else None,
            provider=str(r["provider"]),
            model_id=str(r["model_id"]),
            operation_type=str(r["operation_type"]),
            proxy_width=r["proxy_width"],
            proxy_height=r["proxy_height"],
            proxy_bytes=r["proxy_bytes"],
            input_tokens=int(r["input_tokens"]),
            output_tokens=int(r["output_tokens"]),
            image_tokens=int(r["image_tokens"]),
            estimated_cost_usd=float(r["estimated_cost_usd"]),
            latency_ms=r["latency_ms"],
            http_status=r["http_status"],
            status=r["status"],
            error_message=r["error_message"],
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]

    return CloudSpendSummaryResponse(
        month_utc=month,
        monthly_spent_usd=monthly_spent,
        monthly_budget_usd=monthly_budget,
        total_calls=int(counts["total_calls"]),
        blocked_calls=int(counts["blocked_calls"]),
        entries=entries,
    )


def get_cloud_approval_result(
    conn: sqlite3.Connection,
    approval_id: int,
) -> CloudApprovalResultResponse | None:
    """Return execution status and structured result (e.g. cloud_burst_score winner & rationale) for an approval."""
    ap_row = conn.execute(
        """
        SELECT id, operation_type, provider, model_id, asset_ids_json, status
        FROM ai_approvals
        WHERE id = ?
        """,
        (int(approval_id),),
    ).fetchone()
    if ap_row is None:
        return None

    operation_type = str(ap_row["operation_type"])
    provider = normalize_cloud_provider(str(ap_row["provider"] or "gemini"))
    model_id = str(ap_row["model_id"])
    ap_status = str(ap_row["status"])

    approved_asset_ids: list[int] = []
    if ap_row["asset_ids_json"]:
        try:
            parsed_ids = json.loads(str(ap_row["asset_ids_json"]))
            if isinstance(parsed_ids, list):
                approved_asset_ids = [int(x) for x in parsed_ids]
        except (ValueError, TypeError, json.JSONDecodeError):
            approved_asset_ids = []

    job_row = conn.execute(
        """
        SELECT id, status, payload_json, error_code, last_error
        FROM jobs
        WHERE approval_id = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (int(approval_id),),
    ).fetchone()

    payload: dict[str, Any] = {}
    if job_row is not None and job_row["payload_json"]:
        try:
            parsed_p = json.loads(str(job_row["payload_json"]))
            if isinstance(parsed_p, dict):
                payload = parsed_p
        except json.JSONDecodeError:
            payload = {}

    status: Literal["pending", "running", "succeeded", "failed"]
    error: str | None = None

    if job_row is not None:
        jstatus = str(job_row["status"])
        if jstatus == "succeeded":
            status = "succeeded"
        elif jstatus in ("failed", "dead_letter", "cancelled"):
            status = "failed"
            raw_err = job_row["last_error"] or job_row["error_code"]
            error = str(raw_err) if raw_err else f"Cloud job {jstatus}"
        elif jstatus in ("leased", "running"):
            status = "running"
        else:
            if ap_status in ("expired", "rejected"):
                status = "failed"
                error = f"Cloud approval {ap_status}"
            elif ap_status == "consumed" and "cloud_result" in payload:
                status = "succeeded"
            else:
                status = "pending"
    else:
        if ap_status == "consumed":
            status = "succeeded"
        elif ap_status in ("expired", "rejected"):
            status = "failed"
            error = f"Cloud approval {ap_status}"
        else:
            status = "pending"

    result_obj: CloudBurstScoreResultOut | dict[str, Any] | None = None
    if status == "succeeded":
        raw_result = payload.get("cloud_result")
        if isinstance(raw_result, dict):
            if operation_type == "cloud_burst_score":
                result_obj = CloudBurstScoreResultOut.model_validate(
                    {
                        "best_asset_id": raw_result["best_asset_id"],
                        "rationale": str(raw_result.get("rationale") or ""),
                        "ranking": raw_result.get("ranking") or [],
                        "asset_ids": raw_result.get("asset_ids") or approved_asset_ids,
                        "model_id": str(raw_result.get("model_id") or model_id),
                        "provider": str(raw_result.get("provider") or provider),
                        "burst_group_id": raw_result.get("burst_group_id"),
                    }
                )
            else:
                result_obj = raw_result
        elif operation_type == "cloud_burst_score":
            # Fallback for legacy approvals completed before cloud_result was stored on jobs.payload_json
            ledger_row = conn.execute(
                """
                SELECT asset_id FROM ai_usage_ledger
                WHERE approval_id = ? AND status = 'succeeded'
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(approval_id),),
            ).fetchone()
            best_id: int | None = (
                int(ledger_row["asset_id"])
                if ledger_row is not None and ledger_row["asset_id"] is not None
                else None
            )
            bg_id_raw = payload.get("burst_group_id")
            bg_id = int(bg_id_raw) if bg_id_raw is not None else None
            rationale_text = "Selected by AI as the best shot"
            if bg_id is None and best_id is not None:
                arow = conn.execute(
                    "SELECT burst_group_id FROM assets WHERE id = ?",
                    (best_id,),
                ).fetchone()
                if arow is not None and arow["burst_group_id"] is not None:
                    bg_id = int(arow["burst_group_id"])
            if bg_id is not None:
                bg_row = conn.execute(
                    "SELECT best_asset_id, gemini_rationale FROM burst_groups WHERE id = ?",
                    (bg_id,),
                ).fetchone()
                if bg_row is not None:
                    if best_id is None and bg_row["best_asset_id"] is not None:
                        best_id = int(bg_row["best_asset_id"])
                    if bg_row["gemini_rationale"]:
                        rationale_text = str(bg_row["gemini_rationale"])
            if best_id is not None:
                result_obj = CloudBurstScoreResultOut(
                    best_asset_id=best_id,
                    rationale=rationale_text,
                    ranking=[],
                    asset_ids=approved_asset_ids,
                    model_id=model_id,
                    provider=provider,
                    burst_group_id=bg_id,
                )
        elif operation_type in ("cloud_cleanup_nano", "cloud_synthesize_best"):
            # Fallback for approvals completed before cloud_result was stored on jobs.payload_json
            vrow = conn.execute(
                """
                SELECT id, asset_id, variant_type, width, height, model_id
                FROM asset_variants
                WHERE approval_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(approval_id),),
            ).fetchone()
            if vrow is not None:
                vid = int(vrow["id"])
                result_obj = {
                    "variant_id": vid,
                    "variant_url": f"/media/variant/{vid}",
                    "asset_id": int(vrow["asset_id"]),
                    "variant_type": str(vrow["variant_type"]),
                    "width": int(vrow["width"]) if vrow["width"] is not None else None,
                    "height": int(vrow["height"]) if vrow["height"] is not None else None,
                    "model_id": str(vrow["model_id"] or model_id),
                    "provider": provider,
                }

    return CloudApprovalResultResponse(
        approval_id=int(ap_row["id"]),
        operation_type=operation_type,
        status=status,
        error=error,
        result=result_obj,
    )
