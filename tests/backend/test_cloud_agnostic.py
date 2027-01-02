"""Tests for Provider-Agnostic Cloud AI (Gemini + OpenAI-Compatible) & Bulk Cloud Tagging (cloud_vlm_tag)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig, get_migrations_dir
from mirrormere.db.connection import Database
from mirrormere.db.queries import collections as collections_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as lib_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    AskRequest,
    CloudApproveRequest,
    CloudEstimateRequest,
    CollectionCreate,
    LibraryCreate,
)
from mirrormere.secrets import (
    GEMINI_API_KEY_NAME,
    OPENAI_COMPAT_API_KEY_NAME,
    set_secret,
)
from mirrormere.worker.handlers.ask_agent import run_ask_agent
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    GoogleGenAITransport,
    OpenAICompatCloudTransport,
    _coerce_json_object,
    _should_disable_openai_thinking,
    build_cloud_transport,
)
from mirrormere.worker.handlers.vlm_local import _extract_json_content
from mirrormere.worker.queue import run_worker_once


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )
    cfg.ensure_directories()
    return cfg


def _create_jpeg_with_exif(
    path: Path,
    *,
    width: int = 1600,
    height: int = 1200,
    color: tuple[int, int, int] = (70, 120, 190),
    with_gps: bool = True,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), color)
    img.save(path, format="JPEG", quality=92)
    exiftool = shutil.which("exiftool")
    if exiftool is not None:
        cmd = [
            exiftool,
            "-overwrite_original",
            "-Make=Leica",
            "-Model=Q3",
            "-Artist=TestPhotographer",
            "-DateTimeOriginal=2025:06:15 18:30:00",
        ]
        if with_gps:
            cmd.extend(
                [
                    "-GPSLatitude=48.8566",
                    "-GPSLatitudeRef=N",
                    "-GPSLongitude=2.3522",
                    "-GPSLongitudeRef=E",
                ]
            )
        cmd.append(str(path))
        subprocess.run(cmd, capture_output=True, text=True, check=True)
    return path


def _run_exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool is required for EXIF verification"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, list) and len(parsed) == 1
    return dict(parsed[0])


def _seed_library_and_assets(
    db: Database,
    photos_dir: Path,
    specs: list[dict[str, Any]],
) -> tuple[int, list[int]]:
    """Insert a synthetic library + JPEG assets and return (library_id, asset_ids)."""
    asset_ids: list[int] = []
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Synthetic Cloud Lib", str(photos_dir)),
            ).fetchone()["id"]
        )
        for idx, spec in enumerate(specs):
            filename = spec.get("filename", f"photo_{idx:03d}.jpg")
            year = int(spec.get("year", 2025))
            month = int(spec.get("month", 6))
            day = int(spec.get("day", min(28, idx + 1)))
            has_gps = bool(spec.get("has_gps", False))
            img_path = _create_jpeg_with_exif(
                photos_dir / filename,
                width=int(spec.get("width", 1600)),
                height=int(spec.get("height", 1200)),
                color=spec.get("color", (60 + idx * 15, 110, 175)),
                with_gps=has_gps,
            )
            st = img_path.stat()
            captured_utc = f"{year:04d}-{month:02d}-{day:02d}T12:00:00.000Z"
            aid = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type,
                        file_size, mtime_ns, width, height, aspect_ratio,
                        captured_at_utc, captured_year, captured_month, captured_day,
                        has_gps, status
                    )
                    VALUES (?, ?, '', ?, ?, '.jpg', 'photo', 'image/jpeg', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        lib_id,
                        filename,
                        filename,
                        Path(filename).stem,
                        st.st_size,
                        st.st_mtime_ns,
                        int(spec.get("width", 1600)),
                        int(spec.get("height", 1200)),
                        round(int(spec.get("width", 1600)) / int(spec.get("height", 1200)), 4),
                        captured_utc,
                        year,
                        month,
                        day,
                        1 if has_gps else 0,
                        str(spec.get("status", "active")),
                    ),
                ).fetchone()["id"]
            )
            if has_gps:
                conn.execute(
                    """
                    INSERT INTO asset_locations (
                        asset_id, country_name, city_name, display_path, source, confidence
                    )
                    VALUES (?, 'France', 'Paris', 'France > Paris', 'exif_gps', 1.0)
                    """,
                    (aid,),
                )
            asset_ids.append(aid)
    return lib_id, asset_ids


def _sample_vlm_payload(
    *,
    summary: str = "Golden hour mountain trail overlooking a quiet valley",
    tags: list[str] | None = None,
    with_location: bool = True,
    loc_confidence: float = 0.88,
) -> dict[str, Any]:
    return {
        "scene_summary": summary,
        "tags": tags or ["mountains", "trail", "valley", "golden hour"],
        "subjects": ["hiker"],
        "setting": "outdoor",
        "lighting": "golden_hour",
        "mood": ["serene", "warm"],
        "dominant_colors": ["amber", "slate"],
        "quality": {
            "sharpness": "sharp",
            "exposure": "balanced",
            "framing": "strong",
            "is_screenshot_or_doc": False,
            "aesthetic_tier": 4,
        },
        "ocr_text": None,
        "inferred_location": (
            {
                "landmark": "Dolomites Ridge",
                "city": "Cortina",
                "region": "Veneto",
                "country": "Italy",
                "confidence": loc_confidence,
                "visual_cues": "Distinctive pale limestone peaks",
            }
            if with_location
            else None
        ),
    }


class _RecordingCloudTransport:
    """Mock CloudTransport capturing prompts, uploaded proxy bytes, and returning deterministic JSON."""

    def __init__(
        self,
        *,
        vlm_payload: dict[str, Any] | None = None,
        input_tokens: int = 1200,
        output_tokens: int = 260,
        models: list[dict[str, Any]] | None = None,
    ) -> None:
        self.vlm_payload = vlm_payload or _sample_vlm_payload()
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.models = models or [
            {
                "id": "gpt-4.1-mini",
                "display_name": "GPT-4.1 Mini",
                "supports_vision": True,
                "supports_image_gen": False,
            },
            {
                "id": "text-embedding-3-small",
                "display_name": "Text Embedding 3 Small",
                "supports_vision": False,
                "supports_image_gen": False,
            },
        ]
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.calls.append(
            {
                "model_id": model_id,
                "prompt": prompt,
                "images": list(images),
                "response_schema": response_schema,
            }
        )
        if "tool_calls" in (response_schema.get("properties") or {}):
            data: dict[str, Any] = {"answer": "OpenAI-compatible Ask summary."}
        else:
            data = dict(self.vlm_payload)
        return CloudJsonResponse(
            data=data,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            http_status=200,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise NotImplementedError

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
        reference_images: list[tuple[bytes, str]] | None = None,
    ) -> CloudImageResponse:
        raise NotImplementedError

    def list_models(self) -> list[dict[str, Any]]:
        return list(self.models)

    def test_key(self) -> tuple[bool, str]:
        return True, "Mock cloud endpoint verified"


# ============================================================================
# 1. Migration 0010 Upgrade Test (VACUUM INTO, triggers, rows, settings, lane)
# ============================================================================


def test_migration_0010_upgrade_from_0009(tmp_path: Path) -> None:
    """Upgrade 0009 -> 0010 creates VACUUM INTO backup, preserves rows/FKs/triggers & expands checks."""
    real_migs = get_migrations_dir()
    staged_migs = tmp_path / "migs"
    staged_migs.mkdir()
    for mig in sorted(real_migs.glob("000[1-9]_*.sql")):
        (staged_migs / mig.name).write_text(mig.read_text(encoding="utf-8"), encoding="utf-8")

    db_path = tmp_path / "catalog.db"
    backups_dir = tmp_path / "backups"
    db = Database(db_path)
    try:
        r1 = db.migrate(migrations_dir=staged_migs, backups_dir=backups_dir)
        assert r1.current_version == 9

        # Seed pre-0010 data across ai_model_configs, ai_approvals, jobs, ai_usage_ledger
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Pre10', '/tmp/pre10') RETURNING id"
                ).fetchone()["id"]
            )
            asset_id = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type,
                        file_size, mtime_ns, captured_at_utc,
                        captured_year, captured_month, captured_day
                    )
                    VALUES (?, 'a.jpg', '', 'a.jpg', 'a', '.jpg', 'photo', 'image/jpeg',
                            1000, 1, '2025-05-01T10:00:00Z', 2025, 5, 1)
                    RETURNING id
                    """,
                    (lib_id,),
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
                VALUES ('gemini', 'gemini-4-neon', 'cloud_critique', 'v1', 'v1')
                """
            )
            approval_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id,
                        proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                        estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('asset', 'cloud_edit_propose', 'gemini', 'gemini-4-neon',
                            'vlm_1024', 1024, 1, ?, 0.01, 0.02, 'consumed')
                    RETURNING id
                    """,
                    (json.dumps([asset_id]),),
                ).fetchone()["id"]
            )
            job_id = int(
                conn.execute(
                    """
                    INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key, status)
                    VALUES ('cloud_optin', 'cloud_edit_propose', ?, ?, 'pre_v10:job', 'succeeded')
                    RETURNING id
                    """,
                    (asset_id, approval_id),
                ).fetchone()["id"]
            )
            ledger_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_usage_ledger (
                        approval_id, asset_id, job_id, provider, model_id,
                        operation_type, estimated_cost_usd, status
                    )
                    VALUES (?, ?, ?, 'gemini', 'gemini-4-neon', 'cloud_edit_propose', 0.01, 'succeeded')
                    RETURNING id
                    """,
                    (approval_id, asset_id, job_id),
                ).fetchone()["id"]
            )
            # Ensure cloud_optin lane starts at 2 before 0010 bump
            conn.execute(
                "UPDATE pipeline_lanes SET concurrency_limit = 2 WHERE lane = 'cloud_optin'"
            )

        # Stage 0010 and upgrade
        mig10 = real_migs / "0010_cloud_agnostic_and_bulk_tag.sql"
        (staged_migs / mig10.name).write_text(mig10.read_text(encoding="utf-8"), encoding="utf-8")

        r2 = db.migrate(migrations_dir=staged_migs, backups_dir=backups_dir)
        assert r2.current_version == 10
        assert r2.applied_versions == [10]
        assert r2.backup_path is not None and r2.backup_path.is_file()

        # Idempotent re-run applies nothing
        r3 = db.migrate(migrations_dir=staged_migs, backups_dir=backups_dir)
        assert r3.applied_versions == []
        assert r3.current_version == 10

        with db.read_conn() as conn:
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("SELECT COUNT(*) FROM ai_model_configs").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM ai_approvals").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM ai_usage_ledger").fetchone()[0] == 1

            # Verify cloud_optin bumped to 4 and all 7 new app_settings seeded
            lane_row = conn.execute(
                "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'cloud_optin'"
            ).fetchone()
            assert int(lane_row["concurrency_limit"]) == 4

            all_cfg = settings_q.get_all_settings(conn)
            assert all_cfg["cloud_provider"] == "gemini"
            assert all_cfg["openai_compat_base_url"] == "https://api.openai.com/v1"
            assert all_cfg["openai_compat_model"] == "gpt-4.1-mini"
            assert all_cfg["openai_compat_input_price_per_m"] == "0.40"
            assert all_cfg["openai_compat_output_price_per_m"] == "1.60"
            assert all_cfg["cloud_tag_model"] == "gemini-3.8-flash"
            assert all_cfg["cloud_concurrency"] == "4"

        # Verify append-only triggers on ai_usage_ledger still abort UPDATE and DELETE
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.write_tx() as conn:
            conn.execute(
                "UPDATE ai_usage_ledger SET status = 'failed' WHERE id = ?",
                (ledger_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.write_tx() as conn:
            conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

        # Verify new CHECK constraints accept cloud_vlm_tag and openai_compat
        with db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type, prompt_version, schema_version)
                VALUES ('openai_compat', 'gpt-4.1-mini', 'vlm_tag', 'v1', 'v1')
                """
            )
            ap2 = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id,
                        proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                        estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('batch', 'cloud_vlm_tag', 'openai_compat', 'gpt-4.1-mini',
                            'vlm_1024', 1024, 1, '[1]', 0.001, 0.002, 'approved')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key)
                VALUES ('cloud_optin', 'cloud_vlm_tag', ?, ?, 'cloud_vlm_tag:test')
                """,
                (asset_id, ap2),
            )
    finally:
        db.close()


# ============================================================================
# 2. Write-Only OpenAI-Compatible Secret Storage, Masking & Settings Round-Trip
# ============================================================================


def test_openai_compat_secret_write_only_and_settings_roundtrip(tmp_path: Path) -> None:
    """openai_compat_api_key is write-only (0600 fallback), masked in GET, excluded in export."""
    cfg = _make_config(tmp_path)
    app = create_app(
        config=cfg,
        csrf_token="test-csrf-token",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "test-csrf-token"}
    raw_secret = "sk-proj-supersecret-openai-key-9876"

    with TestClient(app) as client:
        # Initially unconfigured
        s0 = client.get("/api/settings")
        assert s0.status_code == 200
        d0 = s0.json()
        assert d0["secrets"]["gemini_api_key"]["configured"] is False
        assert d0["secrets"]["openai_compat_api_key"]["configured"] is False
        assert d0["settings"]["cloud_provider"] == "gemini"
        assert d0["settings"]["cloud_tag_model"] == "gemini-3.8-flash"
        assert d0["settings"]["cloud_concurrency"] == "4"

        # Save write-only OpenAI-compatible API key
        put_resp = client.put(
            "/api/settings/secrets/openai-compat-api-key",
            json={"api_key": raw_secret},
            headers=headers,
        )
        assert put_resp.status_code == 200
        assert put_resp.json() == {"configured": True, "hint": "...9876"}
        assert raw_secret not in put_resp.text

        # Verify 0600 permissions on fallback file
        fb_mode = stat.S_IMODE(cfg.secrets_fallback_path.stat().st_mode)
        assert fb_mode == 0o600

        # GET /api/settings returns masked hint only, never raw secret
        s1 = client.get("/api/settings")
        assert s1.status_code == 200
        assert raw_secret not in s1.text
        assert s1.json()["secrets"]["openai_compat_api_key"] == {
            "configured": True,
            "hint": "...9876",
        }

        # GET /api/settings/export never leaks secret and lists it in excluded_secrets
        exp = client.get("/api/settings/export")
        assert exp.status_code == 200
        assert raw_secret not in exp.text
        exp_json = exp.json()
        assert "openai_compat_api_key" in exp_json["excluded_secrets"]
        assert "openai_compat_api_key" not in exp_json["settings"]

        # PATCH /api/settings updates cloud provider, custom OpenAI settings & cloud_concurrency
        patch_resp = client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "openai_compat",
                    "openai_compat_base_url": "https://openrouter.ai/api/v1",
                    "openai_compat_model": "openai/gpt-4.1-mini",
                    "openai_compat_input_price_per_m": "0.55",
                    "openai_compat_output_price_per_m": "2.10",
                    "cloud_tag_model": "gemini-3.8-flash",
                    "cloud_concurrency": "6",
                }
            },
            headers=headers,
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()["settings"]
        assert patched["cloud_provider"] == "openai_compat"
        assert patched["openai_compat_base_url"] == "https://openrouter.ai/api/v1"
        assert patched["openai_compat_model"] == "openai/gpt-4.1-mini"
        assert patched["cloud_concurrency"] == "6"

        # Verify pipeline_lanes.concurrency_limit for cloud_optin updated to 6!
        with app.state.db.read_conn() as rconn:
            lane_row = rconn.execute(
                "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'cloud_optin'"
            ).fetchone()
            assert int(lane_row["concurrency_limit"]) == 6

        # DELETE clears key
        del_resp = client.delete(
            "/api/settings/secrets/openai-compat-api-key",
            headers=headers,
        )
        assert del_resp.status_code == 200
        assert del_resp.json() == {"configured": False, "hint": None}


# ============================================================================
# 3. OpenAICompatCloudTransport Mocked HTTP Tests (json_schema + 400 fallback)
# ============================================================================


def test_openai_compat_transport_strict_schema_fallback_and_models() -> None:
    """Test OpenAICompatCloudTransport: strict json_schema, 400->json_object retry, fences, tokens, /models."""
    seen_requests: list[dict[str, Any]] = []
    call_counter = {"chat": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer sk-test-1234"
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "gpt-4.1-mini",
                            "name": "GPT-4.1 Mini",
                            "architecture": {"modality": "text+image->text"},
                        },
                        {
                            "id": "custom/open-vision-7b",
                            "architecture": {"input_modalities": ["text", "image"]},
                        },
                        {
                            "id": "text-embedding-3-large",
                            "architecture": {"input_modalities": ["text"]},
                        },
                    ]
                },
            )
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            seen_requests.append(body)
            call_counter["chat"] += 1
            # First call on fallback test returns HTTP 400 to force json_object retry
            if body.get("model") == "fallback-provider-model" and (
                body.get("response_format", {}).get("type") == "json_schema"
            ):
                return httpx.Response(
                    400,
                    json={"error": {"message": "response_format type json_schema not supported"}},
                )
            # Return fenced JSON with exact token accounting
            content = "```json\n" + json.dumps({"answer": "ok", "score": 9.5}) + "\n```"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 1450, "completion_tokens": 180},
                },
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        transport = build_cloud_transport(
            "openai_compat",
            "sk-test-1234",
            base_url="https://api.example.test/v1",
            http_client=mock_client,
        )
        assert isinstance(transport, OpenAICompatCloudTransport)
        assert isinstance(build_cloud_transport("gemini", "AIzaFakeKey"), GoogleGenAITransport)

        # 1. test_key() & list_models()
        valid, msg = transport.test_key()
        assert valid is True
        assert "3 models" in msg

        models = transport.list_models()
        by_id = {m["id"]: m for m in models}
        assert by_id["gpt-4.1-mini"]["supports_vision"] is True
        assert by_id["custom/open-vision-7b"]["supports_vision"] is True
        assert by_id["text-embedding-3-large"]["supports_vision"] is False
        assert len(models) == 3  # All models kept so any model ID can be picked

        # 2. Strict json_schema call with base64 image data URI
        resp1 = transport.generate_json(
            "gpt-4.1-mini",
            "Describe photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            {"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}},
        )
        assert resp1.data == {"answer": "ok", "score": 9.5}
        assert resp1.input_tokens == 1450
        assert resp1.output_tokens == 180
        assert seen_requests[0]["response_format"]["type"] == "json_schema"
        user_parts = seen_requests[0]["messages"][1]["content"]
        assert user_parts[1]["type"] == "image_url"
        assert user_parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

        # 3. Automatic 400 retry falling back from json_schema -> json_object
        seen_requests.clear()
        resp2 = transport.generate_json(
            "fallback-provider-model",
            "Describe photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            {"type": "object", "properties": {"answer": {"type": "string"}}},
        )
        assert resp2.data["answer"] == "ok"
        assert len(seen_requests) == 2
        assert seen_requests[0]["response_format"]["type"] == "json_schema"
        assert seen_requests[1]["response_format"]["type"] == "json_object"
    finally:
        mock_client.close()


def test_openai_compat_test_and_models_routes_respect_offline_mode(tmp_path: Path) -> None:
    """POST /api/settings/secrets/openai-compat-api-key/test & /api/cloud/models/refresh honor offline_mode."""
    cfg = _make_config(tmp_path)
    mock_transport = _RecordingCloudTransport()
    app = create_app(
        config=cfg,
        csrf_token="csrf-cloud-routes",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
        cloud_transport=mock_transport,
    )
    headers = {"X-Mirrormere-CSRF": "csrf-cloud-routes"}

    with TestClient(app) as client:
        # Missing key -> valid=False
        r_missing = client.post(
            "/api/settings/secrets/openai-compat-api-key/test",
            json={"base_url": "https://openrouter.ai/api/v1"},
            headers=headers,
        )
        assert r_missing.status_code == 200
        assert r_missing.json()["valid"] is False

        # Save base_url + key & test endpoint (stored keyring key only sent to saved base_url)
        client.patch(
            "/api/settings",
            json={"updates": {"openai_compat_base_url": "https://openrouter.ai/api/v1"}},
            headers=headers,
        )
        client.put(
            "/api/settings/secrets/openai-compat-api-key",
            json={"api_key": "sk-test-route-9999"},
            headers=headers,
        )
        r_ok = client.post(
            "/api/settings/secrets/openai-compat-api-key/test",
            json={"base_url": "https://openrouter.ai/api/v1"},
            headers=headers,
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["valid"] is True

        # Refresh models with explicit provider="openai_compat"
        r_models = client.post(
            "/api/cloud/models/refresh",
            json={"provider": "openai_compat", "base_url": "https://openrouter.ai/api/v1"},
            headers=headers,
        )
        assert r_models.status_code == 200
        mdata = r_models.json()
        assert mdata["provider"] == "openai_compat"
        assert len(mdata["models"]) == 2
        assert mdata["models"][0]["id"] == "gpt-4.1-mini"

        # Enable offline_mode -> both routes blocked with HTTP 403
        client.patch(
            "/api/settings",
            json={"updates": {"offline_mode": "true"}},
            headers=headers,
        )
        r_off_test = client.post(
            "/api/settings/secrets/openai-compat-api-key/test",
            json={},
            headers=headers,
        )
        assert r_off_test.status_code == 403
        r_off_models = client.post(
            "/api/cloud/models/refresh",
            json={"provider": "openai_compat"},
            headers=headers,
        )
        assert r_off_models.status_code == 403


# ============================================================================
# 4. Bulk Cloud Tagging (cloud_vlm_tag): Estimate, 12h TTL, 0-EXIF, Cancel Local
# ============================================================================


def test_cloud_vlm_tag_bulk_batch_exif_stripped_and_cancels_local_vlm(tmp_path: Path) -> None:
    """Full cloud_vlm_tag flow: untagged-count, estimate, 12h TTL approval, 0-EXIF, vlm_annotations, local cancel."""
    cfg = _make_config(tmp_path)
    photos_dir = tmp_path / "photos"
    mock_transport = _RecordingCloudTransport()
    app = create_app(
        config=cfg,
        csrf_token="csrf-bulk-tag",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
        cloud_transport=mock_transport,
    )
    headers = {"X-Mirrormere-CSRF": "csrf-bulk-tag"}

    with TestClient(app) as client:
        db: Database = app.state.db
        _, asset_ids = _seed_library_and_assets(
            db,
            photos_dir,
            [
                {"filename": "old_2023.jpg", "year": 2023, "month": 4, "day": 10, "has_gps": False},
                {"filename": "mid_2024.jpg", "year": 2024, "month": 8, "day": 12, "has_gps": False},
                {"filename": "new_2025_a.jpg", "year": 2025, "month": 6, "day": 1, "has_gps": True},
                {"filename": "new_2025_b.jpg", "year": 2025, "month": 6, "day": 2, "has_gps": False},
                {"filename": "new_2025_c.jpg", "year": 2025, "month": 6, "day": 3, "has_gps": False},
            ],
        )
        # Put 2 photos in a manual collection for collection_id filter check
        with db.write_tx() as conn:
            col = collections_q.create_collection(
                conn, CollectionCreate(name="Summer 2025", kind="manual")
            )
            collections_q.add_collection_items(conn, col.id, [asset_ids[2], asset_ids[3]])
            # Enqueue pending local vlm_tag jobs for all 5 photos
            for aid in asset_ids:
                jobs_q.enqueue_job(
                    conn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_tag:{aid}:v1",
                    priority=100,
                    asset_id=aid,
                )

        # Configure OpenAI-compatible provider + write-only key
        client.put(
            "/api/settings/secrets/openai-compat-api-key",
            json={"api_key": "sk-bulk-tag-key-4321"},
            headers=headers,
        )
        client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "openai_compat",
                    "openai_compat_model": "gpt-4.1-mini",
                }
            },
            headers=headers,
        )

        # 1. GET /api/cloud/untagged-count (global, year_filter, collection_id)
        u_all = client.get("/api/cloud/untagged-count")
        assert u_all.status_code == 200
        assert u_all.json()["untagged_count"] == 5

        u_2025 = client.get("/api/cloud/untagged-count?year_filter=2025")
        assert u_2025.status_code == 200
        assert u_2025.json()["untagged_count"] == 3

        u_col = client.get(f"/api/cloud/untagged-count?collection_id={col.id}")
        assert u_col.status_code == 200
        assert u_col.json()["untagged_count"] == 2

        # 2. POST /api/cloud/estimate with empty asset_ids & batch_limit=3 -> newest 3 untagged!
        est_resp = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_vlm_tag", "batch_limit": 3},
            headers=headers,
        )
        assert est_resp.status_code == 200
        est = est_resp.json()
        assert est["provider"] == "openai_compat"
        assert "OpenAI-Compatible" in est["provider_label"]
        assert est["model_id"] == "gpt-4.1-mini"
        assert est["untagged_total"] == 5
        assert est["asset_count"] == 3
        # Newest 3 are asset_ids[4], asset_ids[3], asset_ids[2]
        assert est["asset_ids"] == [asset_ids[4], asset_ids[3], asset_ids[2]]
        assert est["api_key_configured"] is True
        assert est["exif_stripped"] is True
        assert est["estimated_cost_usd"] > 0.0

        # 3. POST /api/cloud/approve (async queue, 12-hour TTL, enqueued_count=3)
        now_before = datetime.now(UTC)
        ap_resp = client.post(
            "/api/cloud/approve",
            json={
                "operation_type": "cloud_vlm_tag",
                "batch_limit": 3,
                "user_confirmed": True,
                "sync_execute": False,
            },
            headers=headers,
        )
        assert ap_resp.status_code == 200
        ap = ap_resp.json()
        assert ap["provider"] == "openai_compat"
        assert ap["enqueued_count"] == 3
        assert ap["status"] == "approved"
        expires_dt = datetime.fromisoformat(ap["expires_at"].replace("Z", "+00:00"))
        ttl_hours = (expires_dt - now_before).total_seconds() / 3600.0
        assert 11.8 <= ttl_hours <= 12.2

        # Execute 1st cloud_vlm_tag job and verify approval stays 'approved' (NOT consumed early!)
        processed_one = run_worker_once(
            db,
            cfg,
            lanes=("cloud_optin",),
            max_jobs=1,
            cloud_transport=mock_transport,
        )
        assert processed_one == 1
        with db.read_conn() as rconn:
            ap_mid = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap["approval_id"],)
            ).fetchone()
            assert ap_mid["status"] == "approved"

        # Execute remaining 2 cloud_vlm_tag jobs
        processed_rest = run_worker_once(
            db,
            cfg,
            lanes=("cloud_optin",),
            max_jobs=10,
            cloud_transport=mock_transport,
        )
        assert processed_rest == 2
        assert len(mock_transport.calls) == 3

        # 4. Verify 0 EXIF / 0 GPS tags on uploaded proxy bytes via real exiftool!
        uploaded_bytes, uploaded_mime = mock_transport.calls[0]["images"][0]
        assert uploaded_mime == "image/jpeg"
        probe_path = tmp_path / "uploaded_proxy.jpg"
        probe_path.write_bytes(uploaded_bytes)
        exif_meta = _run_exiftool_json(probe_path)
        for key in exif_meta:
            assert not key.startswith("EXIF:"), f"Leaked EXIF tag: {key}"
            assert not key.startswith("GPS:"), f"Leaked GPS tag: {key}"
            assert not key.startswith("XMP:"), f"Leaked XMP tag: {key}"
            assert not key.startswith("IPTC:"), f"Leaked IPTC tag: {key}"

        # 5. Verify DB state: vlm_annotations, GPS precedence, search docs, text_embed, cancelled local jobs!
        with db.read_conn() as rconn:
            # Approval now consumed after all 3 jobs completed
            ap_done = rconn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (ap["approval_id"],)
            ).fetchone()
            assert ap_done["status"] == "consumed"

            # Untagged count dropped from 5 -> 2!
            assert edits_q.count_untagged_assets(rconn) == 2

            # Check vlm_annotations + ai_model_configs provenance
            ann_rows = rconn.execute(
                """
                SELECT va.asset_id, va.scene_summary, mc.provider, mc.model_id
                FROM vlm_annotations va
                JOIN ai_model_configs mc ON mc.id = va.model_config_id
                WHERE va.is_active = 1
                ORDER BY va.asset_id ASC
                """
            ).fetchall()
            assert len(ann_rows) == 3
            assert all(r["provider"] == "openai_compat" for r in ann_rows)
            assert all(r["model_id"] == "gpt-4.1-mini" for r in ann_rows)

            # GPS precedence: asset_ids[2] had exif_gps (Paris) -> MUST NOT be overwritten!
            gps_loc = rconn.execute(
                "SELECT source, display_path FROM asset_locations WHERE asset_id = ?",
                (asset_ids[2],),
            ).fetchone()
            assert gps_loc["source"] == "exif_gps"
            assert gps_loc["display_path"] == "France > Paris"

            # Non-GPS asset_ids[4] -> SHOULD receive vlm_inferred location (confidence 0.88 >= 0.75)
            inf_loc = rconn.execute(
                "SELECT source, display_path, confidence FROM asset_locations WHERE asset_id = ?",
                (asset_ids[4],),
            ).fetchone()
            assert inf_loc is not None
            assert inf_loc["source"] == "vlm_inferred"
            assert "Italy" in inf_loc["display_path"]

            # Search docs synced & text_embed jobs enqueued
            for aid in (asset_ids[2], asset_ids[3], asset_ids[4]):
                sdoc = rconn.execute(
                    "SELECT vlm_description FROM asset_search_docs WHERE asset_id = ?",
                    (aid,),
                ).fetchone()
                assert sdoc is not None and "mountain trail" in sdoc["vlm_description"]
                te = rconn.execute(
                    "SELECT status FROM jobs WHERE asset_id = ? AND job_type = 'text_embed'",
                    (aid,),
                ).fetchone()
                assert te is not None and te["status"] == "queued"

            # Duplicate local queued vlm_tag jobs MUST be cancelled for the 3 cloud-tagged photos,
            # while the 2 untouched photos remain queued for Local AI!
            for aid in (asset_ids[2], asset_ids[3], asset_ids[4]):
                loc_job = rconn.execute(
                    "SELECT status, error_code FROM jobs WHERE asset_id = ? AND job_type = 'vlm_tag'",
                    (aid,),
                ).fetchone()
                assert loc_job["status"] == "cancelled"
                assert loc_job["error_code"] == "SUPERSEDED_BY_CLOUD_VLM"

            for aid in (asset_ids[0], asset_ids[1]):
                loc_job = rconn.execute(
                    "SELECT status FROM jobs WHERE asset_id = ? AND job_type = 'vlm_tag'",
                    (aid,),
                ).fetchone()
                assert loc_job["status"] == "queued"

            # Append-only usage ledger recorded 3 succeeded rows under openai_compat
            ledger_rows = rconn.execute(
                "SELECT provider, model_id, operation_type, status, input_tokens, output_tokens, estimated_cost_usd "
                "FROM ai_usage_ledger ORDER BY id ASC"
            ).fetchall()
            assert len(ledger_rows) == 3
            assert all(r["provider"] == "openai_compat" for r in ledger_rows)
            assert all(r["operation_type"] == "cloud_vlm_tag" for r in ledger_rows)
            assert all(r["status"] == "succeeded" for r in ledger_rows)
            assert all(r["input_tokens"] == 1200 and r["output_tokens"] == 260 for r in ledger_rows)
            assert all(r["estimated_cost_usd"] > 0.0 for r in ledger_rows)


# ============================================================================
# 5. Hard Budget Stop Mid-Batch (blocked_budget logged in append-only ledger)
# ============================================================================


def test_cloud_vlm_tag_hard_budget_stop_mid_batch(tmp_path: Path) -> None:
    """When monthly spend hits the cap mid-batch, remaining jobs stop & log blocked_budget."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        photos_dir = tmp_path / "photos"
        _, asset_ids = _seed_library_and_assets(
            db,
            photos_dir,
            [
                {"filename": "b1.jpg", "year": 2025, "month": 7, "day": 1},
                {"filename": "b2.jpg", "year": 2025, "month": 7, "day": 2},
                {"filename": "b3.jpg", "year": 2025, "month": 7, "day": 3},
            ],
        )
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyBudgetTestKey00000000000000001234",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        # Estimate batch of 3 with gemini-3.8-flash, then set monthly budget tight enough
        # for estimate approval, while photo #1's actual token usage consumes the full budget!
        with db.write_tx() as conn:
            est = edits_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    batch_limit=3,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert est.asset_count == 3
            # Budget comfortably covers the pre-flight estimate (~$0.0062)
            tight_budget = round(est.estimated_cost_usd * 1.2, 6)
            settings_q.patch_settings(
                conn, {"cloud_monthly_budget_usd": str(tight_budget)}
            )
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    batch_limit=3,
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert approval.enqueued_count == 3

        # Mock transport reports heavy token usage on photo #1 so actual spend >= tight_budget!
        expensive_transport = _RecordingCloudTransport(
            input_tokens=10_000,  # $0.0075 at $0.75/1M > tight_budget
            output_tokens=2_000,  # $0.0075 at $3.75/1M
        )
        run_worker_once(
            db,
            cfg,
            lanes=("cloud_optin",),
            max_jobs=10,
            cloud_transport=expensive_transport,
            retry_delay_ms=60_000,
        )

        # Transport MUST only have been called ONCE (photo #1); photos #2 & #3 blocked pre-network!
        assert len(expensive_transport.calls) == 1

        with db.read_conn() as rconn:
            rows = rconn.execute(
                "SELECT status, provider, operation_type, estimated_cost_usd "
                "FROM ai_usage_ledger ORDER BY id ASC"
            ).fetchall()
            statuses = [r["status"] for r in rows]
            assert statuses[0] == "succeeded"
            assert statuses.count("blocked_budget") == 2
            assert all(r["provider"] == "gemini" for r in rows)
            assert all(r["operation_type"] == "cloud_vlm_tag" for r in rows)
    finally:
        db.close()


# ============================================================================
# 6. Provider-Aware Pricing, Image Op Defaulting & OpenAI-Compat Cloud Ask
# ============================================================================


def test_provider_pricing_custom_fallback_and_cloud_ask_openai_compat(tmp_path: Path) -> None:
    """Verify built-in OpenAI pricing, custom rate fallback, Gemini-only image ops & cloud_ask."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        photos_dir = tmp_path / "photos"
        _, asset_ids = _seed_library_and_assets(
            db, photos_dir, [{"filename": "ask_1.jpg", "year": 2025, "month": 8, "day": 5}]
        )
        set_secret(
            OPENAI_COMPAT_API_KEY_NAME,
            "sk-ask-compat-key-5555",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            settings_q.patch_settings(
                conn,
                {
                    "cloud_provider": "openai_compat",
                    "openai_compat_model": "custom/vision-xl",
                    "openai_compat_input_price_per_m": "1.25",
                    "openai_compat_output_price_per_m": "5.00",
                },
            )
            # Built-in gpt-4o pricing ($2.50 / $10.00)
            assert edits_q.resolve_text_pricing_per_m(conn, "openai_compat", "gpt-4o") == (2.50, 10.00)
            assert edits_q.resolve_text_pricing_per_m(conn, "openai_compat", "gpt-4.1-mini") == (0.40, 1.60)
            # Unknown custom model falls back to user-configured rates
            assert edits_q.resolve_text_pricing_per_m(
                conn, "openai_compat", "custom/vision-xl"
            ) == (1.25, 5.00)

            # Image cleanup defaults to Gemini even when active cloud_provider is openai_compat
            cleanup_est = edits_q.estimate_cloud_operation(
                conn,
                CloudEstimateRequest(operation_type="cloud_cleanup_nano", asset_ids=[asset_ids[0]]),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert cleanup_est.provider == "gemini"
            assert cleanup_est.api_key_configured is False

            # Explicit provider="openai_compat" on cloud_cleanup_nano is refused cleanly
            with pytest.raises(edits_q.CloudGuardrailError) as exc_info:
                edits_q.create_cloud_approval_and_job(
                    conn,
                    CloudApproveRequest(
                        operation_type="cloud_cleanup_nano",
                        provider="openai_compat",
                        asset_ids=[asset_ids[0]],
                        user_confirmed=True,
                    ),
                    data_dir=cfg.data_dir,
                    use_keyring=False,
                )
            assert exc_info.value.code == "CLOUD_PROVIDER_UNSUPPORTED"

            # cloud_ask approves & runs with openai_compat and records provider='openai_compat'
            ask_approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_ask",
                    instruction="Find my best photos from August 2025",
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert ask_approval.provider == "openai_compat"

        mock_transport = _RecordingCloudTransport(input_tokens=800, output_tokens=200)
        ask_resp = run_ask_agent(
            db,
            cfg,
            AskRequest(
                question="Find my best photos from August 2025",
                provider="cloud",
                approval_id=ask_approval.approval_id,
            ),
            cloud_transport=mock_transport,
        )
        assert "OpenAI-compatible Ask summary" in ask_resp.answer

        with db.read_conn() as rconn:
            ledger = rconn.execute(
                "SELECT provider, model_id, operation_type, status, estimated_cost_usd "
                "FROM ai_usage_ledger WHERE approval_id = ?",
                (ask_approval.approval_id,),
            ).fetchone()
            assert ledger is not None
            assert ledger["provider"] == "openai_compat"
            assert ledger["model_id"] == "custom/vision-xl"
            assert ledger["operation_type"] == "cloud_ask"
            assert ledger["status"] == "succeeded"
            # 800 * 1.25 / 1M + 200 * 5.00 / 1M = 0.001 + 0.001 = 0.002
            assert ledger["estimated_cost_usd"] == pytest.approx(0.002, abs=1e-6)
    finally:
        db.close()


# ============================================================================
# 7. Qwen / DashScope enable_thinking=False, Strict Proxy Fallback & <think> Strip
# ============================================================================


def test_should_disable_openai_thinking_detection() -> None:
    """Verify Qwen / QwenCloud / DashScope / Aliyuncs detection helper."""
    assert _should_disable_openai_thinking("https://qwencloudapi.com/v1", "qwen3.7-flash") is True
    assert (
        _should_disable_openai_thinking(
            "https://dashscope.aliyuncs.com/compatible-mode/v1", "custom-model"
        )
        is True
    )
    assert (
        _should_disable_openai_thinking("https://openrouter.ai/api/v1", "qwen/qwen3-vl-plus")
        is True
    )
    assert _should_disable_openai_thinking("https://api.openai.com/v1", "gpt-4o-mini") is False
    assert _should_disable_openai_thinking("https://openrouter.ai/api/v1", "gpt-4.1-mini") is False


def test_openai_compat_qwen_disables_thinking_and_non_qwen_omits_it() -> None:
    """QwenCloud sends enable_thinking=False; OpenAI non-Qwen models omit enable_thinking."""
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"answer": "ok"})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

        # 1. qwen3.7-flash on qwencloudapi.com -> sends enable_thinking: False
        qwen_transport = OpenAICompatCloudTransport(
            "sk-qwen-test",
            base_url="https://qwencloudapi.com/compatible-mode/v1",
            http_client=mock_client,
        )
        r_qwen = qwen_transport.generate_json(
            "qwen3.7-flash",
            "Analyze this photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            schema,
        )
        assert r_qwen.data == {"answer": "ok"}
        assert len(seen_payloads) == 1
        assert seen_payloads[0]["enable_thinking"] is False
        assert seen_payloads[0]["response_format"]["type"] == "json_schema"

        # 2. Non-Qwen model on api.openai.com -> does NOT send enable_thinking
        seen_payloads.clear()
        openai_transport = OpenAICompatCloudTransport(
            "sk-openai-test",
            base_url="https://api.openai.com/v1",
            http_client=mock_client,
        )
        r_openai = openai_transport.generate_json(
            "gpt-4o-mini",
            "Analyze this photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            schema,
        )
        assert r_openai.data == {"answer": "ok"}
        assert len(seen_payloads) == 1
        assert "enable_thinking" not in seen_payloads[0]
        assert seen_payloads[0]["response_format"]["type"] == "json_schema"
    finally:
        mock_client.close()


def test_openai_compat_qwen_json_object_keeps_thinking_disabled_and_strict_proxy_falls_back() -> None:
    """DashScope json_object fallback preserves enable_thinking=False; strict proxy strips it on 400/422."""
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

    # Case A: DashScope rejects strict json_schema (400) but accepts json_object + enable_thinking=False
    seen_dashscope: list[dict[str, Any]] = []

    def dashscope_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_dashscope.append(body)
        if body.get("response_format", {}).get("type") == "json_schema":
            return httpx.Response(400, json={"error": {"message": "json_schema unsupported"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"answer": "dashscope-ok"}'}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 15},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(dashscope_handler)) as client_ds:
        t_ds = OpenAICompatCloudTransport(
            "sk-ds",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            http_client=client_ds,
        )
        res_ds = t_ds.generate_json("qwen3.5-flash", "Tag photo", [], schema)
        assert res_ds.data == {"answer": "dashscope-ok"}
        assert len(seen_dashscope) == 2
        assert seen_dashscope[0]["enable_thinking"] is False
        assert seen_dashscope[0]["response_format"]["type"] == "json_schema"
        assert seen_dashscope[1]["enable_thinking"] is False
        assert seen_dashscope[1]["response_format"]["type"] == "json_object"

    # Case B: Strict third-party proxy rejects unknown top-level key enable_thinking with HTTP 422
    seen_proxy: list[dict[str, Any]] = []

    def strict_proxy_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_proxy.append(body)
        if "enable_thinking" in body:
            return httpx.Response(
                422, json={"error": {"message": "Unknown parameter: enable_thinking"}}
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '<think>brief thought</think>\n{"answer": "proxy-ok"}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 90, "completion_tokens": 25},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(strict_proxy_handler)) as client_px:
        t_px = OpenAICompatCloudTransport(
            "sk-proxy",
            base_url="https://strict-proxy.example.test/v1",
            http_client=client_px,
        )
        res_px = t_px.generate_json("qwen/qwen3-vl-plus", "Tag photo", [], schema)
        assert res_px.data == {"answer": "proxy-ok"}
        assert len(seen_proxy) == 3
        assert seen_proxy[0]["enable_thinking"] is False
        assert seen_proxy[1]["enable_thinking"] is False
        assert "enable_thinking" not in seen_proxy[2]
        assert seen_proxy[2]["response_format"]["type"] == "json_schema"

    # Case C: Strict proxy rejects BOTH enable_thinking (400) AND json_schema (400) -> json_object without enable_thinking
    seen_both: list[dict[str, Any]] = []

    def strict_both_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_both.append(body)
        if "enable_thinking" in body or body.get("response_format", {}).get("type") == "json_schema":
            return httpx.Response(400, json={"error": {"message": "unsupported parameter"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"answer": "fallback-both-ok"}'}}],
                "usage": {"prompt_tokens": 70, "completion_tokens": 12},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(strict_both_handler)) as client_both:
        t_both = OpenAICompatCloudTransport(
            "sk-both",
            base_url="https://strict-proxy.example.test/v1",
            http_client=client_both,
        )
        res_both = t_both.generate_json("qwen3-vl-plus", "Tag photo", [], schema)
        assert res_both.data == {"answer": "fallback-both-ok"}
        assert len(seen_both) == 4
        assert "enable_thinking" not in seen_both[3]
        assert seen_both[3]["response_format"]["type"] == "json_object"


def test_extract_json_content_strips_think_tags_robustly() -> None:
    """_extract_json_content handles case-insensitive, multiline, fenced, and unclosed <think> tags."""
    # Standard closed <think>...</think>
    assert _extract_json_content('<think>chain of thought</think>\n{"a": 1}') == '{"a": 1}'

    # Case-insensitive & multiline dotall + markdown fence
    raw_upper = '<THINK>\nLine 1\nLine 2\n</THINK>\n```json\n{"scene_summary": "sunset"}\n```'
    assert json.loads(_extract_json_content(raw_upper)) == {"scene_summary": "sunset"}

    # Unclosed leading <think> before JSON object
    raw_unclosed = '<think>still thinking without closing tag\n{"scene_summary": "beach"}'
    assert json.loads(_extract_json_content(raw_unclosed)) == {"scene_summary": "beach"}

    # Unclosed leading <THINK> before fenced JSON
    raw_unclosed_fenced = '<THINK>reasoning\n```json\n{"ok": true}\n```'
    assert json.loads(_extract_json_content(raw_unclosed_fenced)) == {"ok": True}

    # Orphaned closing </think> before JSON object
    raw_orphan_close = 'prompt-injected think\n</think>\n{"tag": "mountain"}'
    assert json.loads(_extract_json_content(raw_orphan_close)) == {"tag": "mountain"}

    # Plain JSON containing </think> inside a string value must NOT be corrupted
    raw_json_literal = '{"ocr_text": "literal </think> tag"}'
    assert json.loads(_extract_json_content(raw_json_literal)) == {
        "ocr_text": "literal </think> tag"
    }


def test_openai_compat_unwraps_single_element_array_and_double_encoded_json() -> None:
    """OpenAICompatCloudTransport unwraps [dict] and double-encoded JSON strings while preserving tokens."""
    schema = {"type": "object", "properties": {"scene_summary": {"type": "string"}}}
    vlm_obj = _sample_vlm_payload(summary="Sunset harbor with sailboats")
    seen_payloads: list[dict[str, Any]] = []

    responses_queue = [
        # 1. Qwen3.7-flash style: valid VlmPhotoAnalysis object wrapped in a 1-element JSON array
        {
            "choices": [
                {
                    "message": {
                        "reasoning_content": "",
                        "content": json.dumps([vlm_obj]),
                    }
                }
            ],
            "usage": {"prompt_tokens": 1345, "completion_tokens": 287},
        },
        # 2. Double-encoded JSON object string
        {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(json.dumps({"scene_summary": "Foggy pine ridge"})),
                    }
                }
            ],
            "usage": {"prompt_tokens": 910, "completion_tokens": 115},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=responses_queue.pop(0))

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        transport = OpenAICompatCloudTransport(
            "sk-qwen-unwrap",
            base_url="https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1",
            http_client=mock_client,
        )

        # Case 1: 1-element [dict] array unwrapped cleanly with exact token preservation
        r1 = transport.generate_json(
            "qwen3.7-flash",
            "Analyze this photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            schema,
        )
        assert r1.data == vlm_obj
        assert r1.input_tokens == 1345
        assert r1.output_tokens == 287
        assert seen_payloads[0]["enable_thinking"] is False
        assert (
            seen_payloads[0]["messages"][0]["content"]
            == "You are a precise vision analysis assistant. "
            "Respond strictly with a single valid JSON object (not a JSON array) "
            "matching the requested schema."
        )

        # Case 2: Double-encoded JSON object string unwrapped cleanly
        r2 = transport.generate_json(
            "qwen3.7-flash",
            "Analyze this photo",
            [(b"\xff\xd8\xff\xd9", "image/jpeg")],
            schema,
        )
        assert r2.data == {"scene_summary": "Foggy pine ridge"}
        assert r2.input_tokens == 910
        assert r2.output_tokens == 115


@pytest.mark.parametrize(
    ("raw_content", "expected_type"),
    [
        ("[]", "list"),
        ("[{}, {}]", "list"),
        ("123", "int"),
    ],
)
def test_openai_compat_rejects_invalid_non_object_json_with_type_error(
    raw_content: str,
    expected_type: str,
) -> None:
    """Empty arrays, multi-element arrays, and scalars raise a type-annotated ValueError."""
    schema = {"type": "object", "properties": {"scene_summary": {"type": "string"}}}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": raw_content}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 5},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        transport = OpenAICompatCloudTransport(
            "sk-reject-test",
            base_url="https://api.openai.com/v1",
            http_client=mock_client,
        )
        with pytest.raises(
            ValueError,
            match=rf"OpenAI-compatible JSON response must be a JSON object \(got {expected_type}\)",
        ):
            transport.generate_json("gpt-4.1-mini", "Analyze", [], schema)

    # Also verify helper directly for Gemini label and single-level string decoding limit
    assert _coerce_json_object([{"ok": True}], provider_label="Gemini") == {"ok": True}
    assert _coerce_json_object('{"ok": true}', provider_label="Gemini") == {"ok": True}
    with pytest.raises(ValueError, match=r"Gemini JSON response must be a JSON object \(got list\)"):
        _coerce_json_object([], provider_label="Gemini")
    with pytest.raises(ValueError, match=r"Gemini JSON response must be a JSON object \(got str\)"):
        _coerce_json_object('"{\\"too_deep\\": true}"', provider_label="Gemini")


def test_vlm_local_unwraps_single_element_array_response(tmp_path: Path) -> None:
    """Local llama-server vlm_tag handler also unwraps 1-element [dict] arrays cleanly."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        _, asset_ids = _seed_library_and_assets(
            db, tmp_path / "photos", [{"filename": "local_qwen.jpg", "has_gps": False}]
        )
        aid = asset_ids[0]
        vlm_obj = _sample_vlm_payload(summary="Local Qwen wrapped in array", with_location=False)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "qwen/qwen3.5-4b",
                                "status": {"value": "loaded"},
                            }
                        ]
                    },
                )
            if request.url.path == "/slots":
                return httpx.Response(200, json=[{"id": 0, "is_processing": False}])
            if request.url.path == "/v1/chat/completions":
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": json.dumps([vlm_obj])}}],
                        "usage": {"prompt_tokens": 420, "completion_tokens": 110},
                    },
                )
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with db.write_tx() as wconn:
                jobs_q.enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_unwrap:{aid}",
                    asset_id=aid,
                )
            assert run_worker_once(db, cfg, lanes=("vlm_local",), http_client=client) == 1

        with db.read_conn() as rconn:
            ann = rconn.execute(
                "SELECT scene_summary FROM vlm_annotations WHERE asset_id = ? AND is_active = 1",
                (aid,),
            ).fetchone()
            assert ann is not None
            assert ann["scene_summary"] == "Local Qwen wrapped in array"
    finally:
        db.close()


# ============================================================================
# 8. Bulk "All Remaining" (>10k cap lift), Chunked Enqueue, 14-Day TTL & Concurrency 16
# ============================================================================


def test_bulk_cloud_vlm_tag_all_remaining_chunked_enqueue_and_14_day_ttl(tmp_path: Path) -> None:
    """All Remaining & >10k batch_limit stay lightweight in estimate, chunk write_tx, and get 14-day TTL."""
    cfg = _make_config(tmp_path)
    app = create_app(
        config=cfg,
        csrf_token="test-csrf-token",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "test-csrf-token"}

    with TestClient(app) as client:
        db: Database = app.state.db
        photos_dir = tmp_path / "bulk_photos"
        photos_dir.mkdir(parents=True, exist_ok=True)
        set_secret(
            OPENAI_COMPAT_API_KEY_NAME,
            "sk-bulk-all-remaining-key-9999",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        # Bulk-seed 2,650 untagged active photos (exceeds both 1,000 TTL threshold and 2,500 tx chunk)
        total_untagged = 2_650
        with db.write_tx() as conn:
            lib = lib_q.create_library(
                conn, LibraryCreate(name="Bulk Library", root_path=str(photos_dir))
            )
            conn.executemany(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type,
                    file_size, mtime_ns, width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    has_gps, status
                )
                VALUES (
                    ?, ?, '', ?, ?, '.jpg',
                    'photo', 'image/jpeg',
                    102400, 1700000000000000000, 640, 480, 1.3333,
                    ?, 2025, 6, 15,
                    0, 'active'
                )
                """,
                [
                    (
                        lib.id,
                        f"img_{i:05d}.jpg",
                        f"img_{i:05d}.jpg",
                        f"img_{i:05d}",
                        f"2025-06-15T{(i // 3600) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d}.000Z",
                    )
                    for i in range(total_untagged)
                ],
            )
            settings_q.patch_settings(
                conn,
                {
                    "cloud_provider": "openai_compat",
                    "openai_compat_model": "qwen3.7-flash",
                    "openai_compat_input_price_per_m": "0.15",
                    "openai_compat_output_price_per_m": "0.60",
                    "cloud_monthly_budget_usd": "0.50",
                },
            )

        # 1. batch_limit > 10,000 is now accepted (up to 500,000), while 500,001 is rejected (422)
        est_large = client.post(
            "/api/cloud/estimate",
            json={
                "operation_type": "cloud_vlm_tag",
                "provider": "openai_compat",
                "batch_limit": 25_000,
            },
            headers=headers,
        )
        assert est_large.status_code == 200
        est_large_body = est_large.json()
        assert est_large_body["asset_count"] == total_untagged
        assert est_large_body["untagged_total"] == total_untagged
        # Lightweight HTTP estimate response: does NOT serialize thousands of IDs over HTTP
        assert est_large_body["asset_ids"] == []

        est_too_big = client.post(
            "/api/cloud/estimate",
            json={
                "operation_type": "cloud_vlm_tag",
                "batch_limit": 500_001,
            },
            headers=headers,
        )
        assert est_too_big.status_code == 422

        # 2. Estimate with all_remaining=True computes exact custom-rate cost & flags tight budget
        est_all = client.post(
            "/api/cloud/estimate",
            json={
                "operation_type": "cloud_vlm_tag",
                "provider": "openai_compat",
                "all_remaining": True,
            },
            headers=headers,
        )
        assert est_all.status_code == 200
        est_body = est_all.json()
        assert est_body["asset_count"] == total_untagged
        assert est_body["untagged_total"] == total_untagged
        assert est_body["asset_ids"] == []
        expected_in = total_untagged * (250 + 1120)
        expected_out = total_untagged * 280
        expected_cost = round(
            (expected_in / 1_000_000.0) * 0.15 + (expected_out / 1_000_000.0) * 0.60, 6
        )
        assert est_body["estimated_input_tokens"] == expected_in
        assert est_body["estimated_output_tokens"] == expected_out
        assert est_body["estimated_cost_usd"] == pytest.approx(expected_cost, abs=1e-6)
        assert est_body["would_exceed_budget"] is True  # ~$0.99 > $0.50 cap

        # Budget guardrail refuses approval before inserting anything
        blocked_ap = client.post(
            "/api/cloud/approve",
            json={
                "operation_type": "cloud_vlm_tag",
                "provider": "openai_compat",
                "all_remaining": True,
                "user_confirmed": True,
                "sync_execute": False,
            },
            headers=headers,
        )
        assert blocked_ap.status_code == 403
        assert "CLOUD_BUDGET_EXCEEDED" in blocked_ap.text

        # 3. Raise monthly budget and approve All Remaining -> chunks write_tx & sets 14-day TTL!
        with db.write_tx() as conn:
            settings_q.patch_settings(conn, {"cloud_monthly_budget_usd": "50.0"})

        write_tx_calls = 0
        orig_write_tx = db.write_tx

        def _counting_write_tx():
            nonlocal write_tx_calls
            write_tx_calls += 1
            return orig_write_tx()

        db.write_tx = _counting_write_tx  # type: ignore[method-assign]
        try:
            ap_resp = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_vlm_tag",
                    "provider": "openai_compat",
                    "all_remaining": True,
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
        finally:
            db.write_tx = orig_write_tx  # type: ignore[method-assign]

        assert ap_resp.status_code == 200, ap_resp.text
        ap_data = ap_resp.json()
        assert ap_data["enqueued_count"] == total_untagged
        assert ap_data["job_id"] > 0
        # 2,650 rows across 2,500-row chunks MUST use >= 2 separate write_tx() transactions!
        assert write_tx_calls >= 2

        with db.read_conn() as rconn:
            ap_row = rconn.execute(
                "SELECT asset_count, approved_at, expires_at FROM ai_approvals WHERE id = ?",
                (ap_data["approval_id"],),
            ).fetchone()
            assert ap_row is not None
            assert int(ap_row["asset_count"]) == total_untagged
            approved_dt = datetime.fromisoformat(str(ap_row["approved_at"]).replace("Z", "+00:00"))
            expires_dt = datetime.fromisoformat(str(ap_row["expires_at"]).replace("Z", "+00:00"))
            ttl_hours = (expires_dt - approved_dt).total_seconds() / 3600.0
            assert ttl_hours == pytest.approx(14 * 24, abs=0.05)

            queued_cnt = int(
                rconn.execute(
                    "SELECT COUNT(*) AS cnt FROM jobs WHERE approval_id = ? AND status = 'queued'",
                    (ap_data["approval_id"],),
                ).fetchone()["cnt"]
            )
            assert queued_cnt == total_untagged

            # Verify worker-side validate_cloud_approval works on large cached approval
            sample_ids = [
                int(r["id"])
                for r in rconn.execute("SELECT id FROM assets ORDER BY id ASC LIMIT 2").fetchall()
            ]
            ok1, reason1, _ = edits_q.validate_cloud_approval(
                rconn, ap_data["approval_id"], [sample_ids[0]]
            )
            ok2, reason2, _ = edits_q.validate_cloud_approval(
                rconn, ap_data["approval_id"], [sample_ids[1]]
            )
            ok_bad, reason_bad, _ = edits_q.validate_cloud_approval(
                rconn, ap_data["approval_id"], [999_999_999]
            )
            assert ok1 is True and reason1 is None
            assert ok2 is True and reason2 is None
            assert ok_bad is False and reason_bad == "blocked_unapproved"

        # 4. Small bulk batch (<= 1,000) keeps shorter 12-hour TTL
        ap_small = client.post(
            "/api/cloud/approve",
            json={
                "operation_type": "cloud_vlm_tag",
                "provider": "openai_compat",
                "batch_limit": 10,
                "user_confirmed": True,
                "sync_execute": False,
            },
            headers=headers,
        )
        assert ap_small.status_code == 200
        with db.read_conn() as rconn:
            s_row = rconn.execute(
                "SELECT approved_at, expires_at FROM ai_approvals WHERE id = ?",
                (ap_small.json()["approval_id"],),
            ).fetchone()
            s_app = datetime.fromisoformat(str(s_row["approved_at"]).replace("Z", "+00:00"))
            s_exp = datetime.fromisoformat(str(s_row["expires_at"]).replace("Z", "+00:00"))
            assert (s_exp - s_app).total_seconds() / 3600.0 == pytest.approx(12.0, abs=0.05)


def test_cloud_concurrency_accepts_1_to_16_and_rejects_17(tmp_path: Path) -> None:
    """PATCH /api/settings accepts cloud_concurrency 1..16 (updating pipeline_lanes) and rejects 17."""
    cfg = _make_config(tmp_path)
    app = create_app(
        config=cfg,
        csrf_token="test-csrf-token",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "test-csrf-token"}

    with TestClient(app) as client:
        # Default remains 4
        s0 = client.get("/api/settings")
        assert s0.status_code == 200
        assert s0.json()["settings"]["cloud_concurrency"] == "4"

        # Valid boundaries: 1, 12, 16
        for val in ("1", "12", "16"):
            resp = client.patch(
                "/api/settings",
                json={"updates": {"cloud_concurrency": val}},
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["settings"]["cloud_concurrency"] == val
            with app.state.db.read_conn() as rconn:
                lane_row = rconn.execute(
                    "SELECT concurrency_limit FROM pipeline_lanes WHERE lane = 'cloud_optin'"
                ).fetchone()
                assert int(lane_row["concurrency_limit"]) == int(val)

        # Out-of-range or non-integer values are rejected with HTTP 400
        for bad_val in ("0", "-1", "17", "24", "4.5", "fast"):
            bad_resp = client.patch(
                "/api/settings",
                json={"updates": {"cloud_concurrency": bad_val}},
                headers=headers,
            )
            assert bad_resp.status_code == 400, f"Expected 400 for {bad_val!r}, got {bad_resp.status_code}"
            assert "1 and 16" in bad_resp.text


# ============================================================================
# 9. Per-Task Cloud Provider Routing (Tagging vs Reasoning vs Image Cleanup)
# ============================================================================


def test_per_task_cloud_provider_routing_and_fallback(tmp_path: Path) -> None:
    """Simultaneous split routing: tagging->openai_compat, reasoning/Ask->gemini, cleanup->gemini, with fallback."""
    cfg = _make_config(tmp_path)
    app = create_app(
        config=cfg,
        csrf_token="test-csrf-token",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "test-csrf-token"}

    with TestClient(app) as client:
        db: Database = app.state.db
        photos_dir = tmp_path / "routing_photos"
        _, asset_ids = _seed_library_and_assets(
            db,
            photos_dir,
            [
                {"filename": "r1.jpg", "year": 2025, "month": 9, "day": 1},
                {"filename": "r2.jpg", "year": 2025, "month": 9, "day": 2},
            ],
        )
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyRoutingGeminiKey000000000000123",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )
        set_secret(
            OPENAI_COMPAT_API_KEY_NAME,
            "sk-routing-openai-key-000000000000456",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        # 1. Invalid per-task values are rejected with HTTP 400
        for key in ("cloud_provider_tagging", "cloud_provider_reasoning"):
            bad = client.patch(
                "/api/settings",
                json={"updates": {key: "unknown_provider"}},
                headers=headers,
            )
            assert bad.status_code == 400
            assert key in bad.text

        # 2. Configure simultaneous split routing:
        #    Bulk Tagging -> openai_compat (qwen3.7-flash)
        #    Critique / Books / Ask -> gemini (gemini-4-neon)
        patch_resp = client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "gemini",
                    "cloud_provider_tagging": "openai_compat",
                    "cloud_provider_reasoning": "gemini",
                    "openai_compat_model": "qwen3.7-flash",
                    "cloud_model_reasoning": "gemini-4-neon",
                }
            },
            headers=headers,
        )
        assert patch_resp.status_code == 200, patch_resp.text
        st = patch_resp.json()["settings"]
        assert st["cloud_provider_tagging"] == "openai_compat"
        assert st["cloud_provider_reasoning"] == "gemini"

        # 3. Estimate each operation WITHOUT explicit provider -> routed per task!
        est_tag = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_vlm_tag", "batch_limit": 2},
            headers=headers,
        )
        assert est_tag.status_code == 200
        assert est_tag.json()["provider"] == "openai_compat"
        assert est_tag.json()["model_id"] == "qwen3.7-flash"

        for reasoning_op, extra in (
            ("cloud_edit_propose", {"asset_ids": [asset_ids[0]]}),
            ("cloud_burst_score", {"asset_ids": asset_ids}),
            ("cloud_book_curate", {"asset_ids": asset_ids}),
            ("cloud_ask", {"asset_ids": [], "instruction": "Best photos from September?"}),
        ):
            est_r = client.post(
                "/api/cloud/estimate",
                json={"operation_type": reasoning_op, **extra},
                headers=headers,
            )
            assert est_r.status_code == 200, est_r.text
            assert est_r.json()["provider"] == "gemini", f"Wrong provider for {reasoning_op}"
            assert est_r.json()["model_id"] == "gemini-4-neon"

        # Cleanup & Best Take always route to Gemini
        est_cleanup = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_cleanup_nano", "asset_ids": [asset_ids[0]]},
            headers=headers,
        )
        assert est_cleanup.status_code == 200
        assert est_cleanup.json()["provider"] == "gemini"

        est_synth = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_synthesize_best", "asset_ids": asset_ids},
            headers=headers,
        )
        assert est_synth.status_code == 200
        assert est_synth.json()["provider"] == "gemini"

        # Explicit provider override on request still wins first
        est_override = client.post(
            "/api/cloud/estimate",
            json={
                "operation_type": "cloud_vlm_tag",
                "provider": "gemini",
                "batch_limit": 2,
            },
            headers=headers,
        )
        assert est_override.status_code == 200
        assert est_override.json()["provider"] == "gemini"

        # 4. Ask Mirrormere respects cloud_provider_reasoning (both approved & unapproved audit log)
        with db.write_tx() as conn:
            settings_q.patch_settings(
                conn,
                {
                    "cloud_provider": "gemini",
                    "cloud_provider_tagging": "gemini",
                    "cloud_provider_reasoning": "openai_compat",
                },
            )
            assert edits_q.get_task_cloud_provider(conn, "cloud_vlm_tag") == "gemini"
            assert edits_q.get_task_cloud_provider(conn, "cloud_ask") == "openai_compat"
            assert edits_q.get_task_cloud_provider(conn, "cloud_edit_propose") == "openai_compat"
            assert edits_q.get_task_cloud_provider(conn, "cloud_cleanup_nano") == "gemini"

            ask_ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_ask",
                    instruction="Show September highlights",
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert ask_ap.provider == "openai_compat"

        mock_transport = _RecordingCloudTransport(input_tokens=600, output_tokens=150)
        ask_res = run_ask_agent(
            db,
            cfg,
            AskRequest(
                question="Show September highlights",
                provider="cloud",
                approval_id=ask_ap.approval_id,
            ),
            cloud_transport=mock_transport,
        )
        assert "OpenAI-compatible Ask summary" in ask_res.answer

        # Unapproved Ask logs provider from get_task_cloud_provider(conn, "cloud_ask") -> openai_compat
        with pytest.raises(edits_q.CloudGuardrailError):
            run_ask_agent(
                db,
                cfg,
                AskRequest(question="Unapproved question", provider="cloud", approval_id=None),
                cloud_transport=mock_transport,
            )
        with db.read_conn() as rconn:
            blocked_row = rconn.execute(
                """
                SELECT provider, status FROM ai_usage_ledger
                WHERE operation_type = 'cloud_ask' AND status = 'blocked_unapproved'
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
            assert blocked_row is not None
            assert blocked_row["provider"] == "openai_compat"

        # 5. Clearing per-task keys ("") falls back cleanly to legacy cloud_provider
        clear_resp = client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "openai_compat",
                    "cloud_provider_tagging": "",
                    "cloud_provider_reasoning": "",
                }
            },
            headers=headers,
        )
        assert clear_resp.status_code == 200
        with db.read_conn() as rconn:
            assert edits_q.get_task_cloud_provider(rconn, "cloud_vlm_tag") == "openai_compat"
            assert edits_q.get_task_cloud_provider(rconn, "cloud_edit_propose") == "openai_compat"
            assert edits_q.get_task_cloud_provider(rconn, "cloud_ask") == "openai_compat"
            assert edits_q.get_task_cloud_provider(rconn, "cloud_cleanup_nano") == "gemini"
            assert edits_q.get_task_cloud_provider(rconn, "cloud_synthesize_best") == "gemini"


def test_openai_compat_reasoning_model_routing_and_fallback(tmp_path: Path) -> None:
    """openai_compat_reasoning_model applies to critique/books/burst/Ask while bulk tagging uses openai_compat_model, with clean fallback when unset."""
    cfg = _make_config(tmp_path)
    photos_dir = tmp_path / "photos"
    app = create_app(
        config=cfg,
        csrf_token="csrf-oai-reasoning-model",
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "csrf-oai-reasoning-model"}

    with TestClient(app) as client:
        db: Database = app.state.db
        _, asset_ids = _seed_library_and_assets(
            db,
            photos_dir,
            [
                {"filename": "alpine_01.jpg", "year": 2025, "month": 9, "day": 10},
                {"filename": "alpine_02.jpg", "year": 2025, "month": 9, "day": 11},
            ],
        )
        set_secret(
            OPENAI_COMPAT_API_KEY_NAME,
            "sk-openai-reasoning-test-88",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        # Default settings expose empty openai_compat_reasoning_model
        s0 = client.get("/api/settings")
        assert s0.status_code == 200
        assert s0.json()["settings"]["openai_compat_reasoning_model"] == ""

        # Reject invalid multiline control characters
        bad = client.patch(
            "/api/settings",
            json={"updates": {"openai_compat_reasoning_model": "qwen4-max\ninjected"}},
            headers=headers,
        )
        assert bad.status_code == 400

        # Configure distinct fast bulk model + strong reasoning model
        patch_ok = client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "openai_compat",
                    "cloud_provider_tagging": "openai_compat",
                    "cloud_provider_reasoning": "openai_compat",
                    "openai_compat_model": "qwen3.7-flash",
                    "openai_compat_reasoning_model": "  qwen4-max  ",
                }
            },
            headers=headers,
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["settings"]["openai_compat_reasoning_model"] == "qwen4-max"

        # cloud_vlm_tag continues using openai_compat_model (fast)
        est_tag = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_vlm_tag", "batch_limit": 2},
            headers=headers,
        )
        assert est_tag.status_code == 200
        assert est_tag.json()["model_id"] == "qwen3.7-flash"

        # Critique, burst, book curation, and Ask all use openai_compat_reasoning_model (strong)
        for op_type, extra in (
            ("cloud_edit_propose", {"asset_ids": [asset_ids[0]]}),
            ("cloud_burst_score", {"asset_ids": asset_ids}),
            ("cloud_book_curate", {"asset_ids": asset_ids}),
            ("cloud_ask", {"asset_ids": [], "instruction": "Summarize September photos"}),
        ):
            est = client.post(
                "/api/cloud/estimate",
                json={"operation_type": op_type, **extra},
                headers=headers,
            )
            assert est.status_code == 200, op_type
            assert est.json()["model_id"] == "qwen4-max", op_type

        # Ask agent uses openai_compat_reasoning_model on approved run and blocked audit log
        with db.write_tx() as conn:
            ask_ap = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_ask",
                    instruction="Pick sharpest Alpine shot",
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert ask_ap.model_id == "qwen4-max"

        mock_transport = _RecordingCloudTransport(input_tokens=500, output_tokens=120)
        ask_res = run_ask_agent(
            db,
            cfg,
            AskRequest(
                question="Pick sharpest Alpine shot",
                provider="cloud",
                approval_id=ask_ap.approval_id,
            ),
            cloud_transport=mock_transport,
        )
        assert ask_res.provider_used == "cloud:qwen4-max"
        assert mock_transport.calls[-1]["model_id"] == "qwen4-max"

        with pytest.raises(edits_q.CloudGuardrailError):
            run_ask_agent(
                db,
                cfg,
                AskRequest(question="Blocked question", provider="cloud", approval_id=None),
                cloud_transport=mock_transport,
            )
        with db.read_conn() as rconn:
            blocked_row = rconn.execute(
                """
                SELECT provider, model_id FROM ai_usage_ledger
                WHERE operation_type = 'cloud_ask' AND status = 'blocked_unapproved'
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
            assert blocked_row is not None
            assert blocked_row["provider"] == "openai_compat"
            assert blocked_row["model_id"] == "qwen4-max"

        # Clearing openai_compat_reasoning_model falls back cleanly to openai_compat_model
        clear_ok = client.patch(
            "/api/settings",
            json={"updates": {"openai_compat_reasoning_model": ""}},
            headers=headers,
        )
        assert clear_ok.status_code == 200
        assert clear_ok.json()["settings"]["openai_compat_reasoning_model"] == ""

        for op_type, extra in (
            ("cloud_vlm_tag", {"batch_limit": 2}),
            ("cloud_edit_propose", {"asset_ids": [asset_ids[0]]}),
            ("cloud_book_curate", {"asset_ids": asset_ids}),
            ("cloud_ask", {"asset_ids": [], "instruction": "Fallback Ask check"}),
        ):
            est = client.post(
                "/api/cloud/estimate",
                json={"operation_type": op_type, **extra},
                headers=headers,
            )
            assert est.status_code == 200, op_type
            assert est.json()["model_id"] == "qwen3.7-flash", op_type

        with pytest.raises(edits_q.CloudGuardrailError):
            run_ask_agent(
                db,
                cfg,
                AskRequest(question="Fallback blocked", provider="cloud", approval_id=None),
                cloud_transport=mock_transport,
            )
        with db.read_conn() as rconn:
            blocked_row2 = rconn.execute(
                """
                SELECT model_id FROM ai_usage_ledger
                WHERE operation_type = 'cloud_ask' AND status = 'blocked_unapproved'
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
            assert blocked_row2 is not None
            assert blocked_row2["model_id"] == "qwen3.7-flash"

