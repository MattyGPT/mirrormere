"""Tests for live per-photo cloud job tracking, duplicate guard, prompt-guided edits & full-res render-version."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import CloudApproveRequest, LibraryCreate, ParametricRecipe
from mirrormere.secrets import (
    GEMINI_API_KEY_NAME,
    OPENAI_COMPAT_API_KEY_NAME,
    set_secret,
)
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    OpenAICompatCloudTransport,
    execute_cloud_job,
)
from mirrormere.worker.handlers.edit_renderer import (
    append_mirrormere_software,
    apply_exif_and_software_tag,
    apply_parametric_recipe_fullres,
)
from mirrormere.worker.handlers.luts import apply_lut_to_rgb
from mirrormere.worker.handlers.masking import generate_asset_mask
from mirrormere.worker.handlers.proxies import PROXY_TIERS, ensure_proxy
from mirrormere.worker.handlers.scanner import reconcile_library


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool is required for EXIF verification tests"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", "-n", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, list) and parsed
    return dict(parsed[0])


def _make_rich_jpeg_with_exif(
    path: Path,
    *,
    size: tuple[int, int] = (400, 260),
    software: str = "DxO PhotoLab 8",
    creator_tool: str = "DxO PhotoLab 8",
) -> None:
    """Create a rich gradient JPEG with camera, DateTimeOriginal, GPS, Software & CreatorTool EXIF."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.clip((xx / max(w - 1, 1)) * 220 + 20, 0, 255).astype(np.uint8)
    g = np.clip((yy / max(h - 1, 1)) * 200 + 30, 0, 255).astype(np.uint8)
    b = np.clip(180 - (xx / max(w - 1, 1)) * 110, 0, 255).astype(np.uint8)
    arr = np.stack([r, g, b], axis=-1)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="JPEG", quality=95)

    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool must be installed"
    cmd = [
        exiftool,
        "-overwrite_original",
        "-Make=Sony",
        "-Model=ILCE-7M4",
        "-DateTimeOriginal=2025:12:25 18:30:00",
        "-GPSLatitude=37.7749",
        "-GPSLatitudeRef=N",
        "-GPSLongitude=122.4194",
        "-GPSLongitudeRef=W",
        f"-EXIF:Software={software}",
        f"-XMP:CreatorTool={creator_tool}",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _setup_stack(
    tmp_path: Path,
    *,
    cloud_transport: Any | None = None,
    software: str = "DxO PhotoLab 8",
    creator_tool: str = "DxO PhotoLab 8",
) -> tuple[Any, BootstrapConfig, Database, int, int, Path]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    photos_dir = tmp_path / "library_photos"
    img_path = photos_dir / "holiday_portrait.jpg"
    _make_rich_jpeg_with_exif(
        img_path,
        size=(400, 260),
        software=software,
        creator_tool=creator_tool,
    )

    with db.write_tx() as conn:
        lib = libs_q.create_library(
            conn,
            LibraryCreate(name="TestLib", root_path=str(photos_dir)),
        )
        settings_q.patch_settings(
            conn,
            {"offline_mode": "false", "cloud_monthly_budget_usd": "25.00"},
        )
    reconcile_library(db, lib.id)
    with db.read_conn() as conn:
        row = conn.execute("SELECT id FROM assets ORDER BY id ASC LIMIT 1").fetchone()
        assert row is not None
        asset_id = int(row["id"])

    set_secret(GEMINI_API_KEY_NAME, "AIzaFakeGeminiKeyForTests1234", data_dir=cfg.data_dir, use_keyring=False)
    set_secret(OPENAI_COMPAT_API_KEY_NAME, "sk-fake-openai-compat-key-1234", data_dir=cfg.data_dir, use_keyring=False)

    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        cloud_transport=cloud_transport,
    )
    return app, cfg, db, lib.id, asset_id, img_path


class _CaptureCloudTransport:
    """Mock CloudTransport capturing outgoing prompt/schema/images and returning configurable JSON."""

    def __init__(self, json_response: dict[str, Any]) -> None:
        self.json_response = json_response
        self.prompts: list[str] = []
        self.schemas: list[dict[str, Any]] = []
        self.models: list[str] = []
        self.images: list[list[tuple[bytes, str]]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.models.append(model_id)
        self.prompts.append(prompt)
        self.schemas.append(response_schema)
        self.images.append(images)
        return CloudJsonResponse(
            data=self.json_response,
            input_tokens=1450,
            output_tokens=620,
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
        return []

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


# ============================================================================
# 1. Live Per-Photo In-Flight Cloud Job Tracking & HTTP 409 Duplicate Guard
# ============================================================================


def test_active_cloud_jobs_tracking_and_duplicate_409_guard(tmp_path: Path) -> None:
    """Verify active_cloud_jobs in /edits & /cloud-jobs, multi-asset matching, and 409 duplicate guard."""
    app, _cfg, db, _lib_id, asset_id, _img_path = _setup_stack(tmp_path)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Initially no active cloud jobs
            r0 = client.get(f"/api/assets/{asset_id}/cloud-jobs")
            assert r0.status_code == 200
            assert r0.json() == []
            assert client.get(f"/api/assets/{asset_id}/edits").json()["active_cloud_jobs"] == []

            # 404 on unknown asset
            assert client.get("/api/assets/999999/cloud-jobs").status_code == 404

            # Approve a guided cloud_edit_propose (queued, sync_execute=False)
            ap1 = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_edit_propose",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "Warm Portrait",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert ap1.status_code == 200
            job1_id = ap1.json()["job_id"]
            approval1_id = ap1.json()["approval_id"]

            # Verify ai_approvals persisted instruction_prompt
            with db.read_conn() as conn:
                ap_row = conn.execute(
                    "SELECT instruction_prompt FROM ai_approvals WHERE id = ?",
                    (approval1_id,),
                ).fetchone()
                assert ap_row is not None
                assert ap_row["instruction_prompt"] == "Warm Portrait"

            # Verify active_cloud_jobs appears in BOTH endpoints
            jobs_list = client.get(f"/api/assets/{asset_id}/cloud-jobs").json()
            assert len(jobs_list) == 1
            assert jobs_list[0]["job_id"] == job1_id
            assert jobs_list[0]["job_type"] == "cloud_edit_propose"
            assert jobs_list[0]["status"] == "queued"
            assert jobs_list[0]["provider"] == "gemini"
            assert jobs_list[0]["model_id"] == "gemini-4-neon"
            assert jobs_list[0]["instruction_prompt"] == "Warm Portrait"
            assert jobs_list[0]["started_at"] is None

            edits_resp = client.get(f"/api/assets/{asset_id}/edits").json()
            assert len(edits_resp["active_cloud_jobs"]) == 1
            assert edits_resp["active_cloud_jobs"][0]["job_id"] == job1_id

            # Accidental double-click on cloud_edit_propose MUST return HTTP 409!
            dup1 = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_edit_propose",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "Moody Cinematic",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert dup1.status_code == 409
            assert "already running" in dup1.json()["detail"].lower()

            # Transition job1 to 'running' with leased_at -> started_at populates!
            with db.write_tx() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'running', leased_at = 1766188800 WHERE id = ?",
                    (job1_id,),
                )
            running_list = client.get(f"/api/assets/{asset_id}/cloud-jobs").json()
            assert running_list[0]["status"] == "running"
            assert running_list[0]["started_at"] is not None
            assert running_list[0]["started_at"].startswith("2025-12-20T")

            # Cleanup job with prompt is allowed concurrently alongside cloud_edit_propose
            ap_clean = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "Remove   power lines",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert ap_clean.status_code == 200
            clean_job_id = ap_clean.json()["job_id"]

            # Same normalized cleanup prompt -> HTTP 409 duplicate guard!
            dup_clean = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "  remove power   LINES ",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert dup_clean.status_code == 409

            # Different cleanup prompt -> allowed!
            diff_clean = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "Soften harsh glare on glasses",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert diff_clean.status_code == 200
            assert len(client.get(f"/api/assets/{asset_id}/cloud-jobs").json()) == 3

            # Multi-photo cloud_burst_score (job.asset_id IS NULL, matched via ai_approvals.asset_ids_json)
            with db.write_tx() as conn:
                b_ap = conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id,
                        proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                        estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('burst', 'cloud_burst_score', 'gemini', 'gemini-4-neon',
                            'grid_640', 640, 2, ?, 0.005, 0.01, 'approved')
                    RETURNING id
                    """,
                    (json.dumps([asset_id, 999]),),
                ).fetchone()["id"]
                conn.execute(
                    """
                    INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key, payload_json, status)
                    VALUES ('cloud_optin', 'cloud_burst_score', NULL, ?, 'burst:test:1', '{}', 'queued')
                    """,
                    (b_ap,),
                )
            all_active = client.get(f"/api/assets/{asset_id}/cloud-jobs").json()
            assert any(j["job_type"] == "cloud_burst_score" for j in all_active)

            # Complete all jobs -> active_cloud_jobs empties & new cloud_edit_propose succeeds!
            with db.write_tx() as conn:
                conn.execute("UPDATE jobs SET status = 'succeeded' WHERE lane = 'cloud_optin'")
            assert client.get(f"/api/assets/{asset_id}/cloud-jobs").json() == []
            assert clean_job_id > 0

            ap_after = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_edit_propose",
                    "asset_ids": [asset_id],
                    "instruction_prompt": "Crisp B&W",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert ap_after.status_code == 200
    finally:
        db.close()


# ============================================================================
# 2. Prompt-Guided Edit Proposals (Gemini & OpenAI-Compatible Transports)
# ============================================================================


def test_prompt_guided_cloud_edit_propose_gemini_and_openai_compat(tmp_path: Path) -> None:
    """Verify instruction_prompt guides BOTH Gemini and OpenAI-Compatible to return clamped multi-options."""
    gemini_mock = _CaptureCloudTransport(
        json_response={
            "options": [
                {
                    "title": "Warm Golden Portrait",
                    "rationale": "Faithful warm skin tones, gentle shadow lift, and tighter vertical crop.",
                    "recipe": {
                        "exposure_ev": 2.8,  # clamped -> 1.5
                        "contrast": 14.0,
                        "shadows": 68.0,  # clamped -> 50.0
                        "highlights": -18.0,
                        "temperature": 48.0,  # alias -> temp_shift clamped -> 35.0
                        "tint": 4.0,
                        "vibrance": 16.0,
                        "straighten_deg": -14.5,  # clamped -> -10.0
                        "crop": {"x": 0.12, "y": 0.05, "w": 0.72, "h": 0.90},
                        "lut_id": "film_portra_subtle",
                        "lut_strength": 0.55,
                    },
                },
                {
                    "title": "Natural Warmth (Subtle)",
                    "rationale": "Restrained variation preserving ambient cool background contrast.",
                    "recipe": {
                        "exposure_ev": 0.25,
                        "shadows": 18.0,
                        "temp_shift": 10.0,
                        "vibrance": 8.0,
                        "lut_id": "nonexistent_hallucinated_lut",  # safely dropped to None
                    },
                },
                {
                    "title": "Editorial Tight Frame",
                    "rationale": "Complementary tighter framing with crisp micro-contrast.",
                    "recipe": {
                        "crop_x": 0.15,
                        "crop_y": 0.08,
                        "crop_w": 0.70,
                        "crop_h": 0.84,
                        "clarity": 12.0,
                        "contrast": 10.0,
                    },
                },
            ],
            "cleanup_suggestions": [
                {
                    "title": "Remove Background Exit Sign",
                    "rationale": "Red glow distracts behind subject.",
                    "instruction": "Remove the bright red exit sign in the upper right corner",
                    "target_bbox": [0.75, 0.05, 0.20, 0.15],
                }
            ],
        }
    )

    app, cfg, db, _lib_id, asset_id, _img_path = _setup_stack(tmp_path, cloud_transport=gemini_mock)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Gemini guided proposal via POST /api/cloud/approve (sync_execute=True)
            prompt_text = "warmer skin tones, lift shadows, tighter vertical crop"
            est = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_edit_propose",
                    "asset_ids": [asset_id],
                    "instruction_prompt": prompt_text,
                },
                headers=headers,
            )
            assert est.status_code == 200
            assert est.json()["provider"] == "gemini"

            ap = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_edit_propose",
                    "asset_ids": [asset_id],
                    "instruction_prompt": prompt_text,
                    "user_confirmed": True,
                    "sync_execute": True,
                },
                headers=headers,
            )
            assert ap.status_code == 200
            assert ap.json()["status"] == "consumed"

        # Verify prompt passed to Gemini included user's instruction_prompt and asked for 2-3 options
        assert len(gemini_mock.prompts) == 1
        assert prompt_text in gemini_mock.prompts[0]
        assert "2 to 3" in gemini_mock.prompts[0]
        assert "options" in gemini_mock.schemas[0]["properties"]

        with db.read_conn() as conn:
            edits = edits_q.get_asset_edits(conn, asset_id)
            param_props = [p for p in edits.proposals if p.track == "parametric"]
            clean_props = [p for p in edits.proposals if p.track == "generative_cleanup"]
            assert len(param_props) == 3
            assert len(clean_props) == 1

            by_title = {p.title: p for p in param_props}
            p_warm = by_title["Warm Golden Portrait"]
            assert p_warm.recipe is not None
            assert p_warm.recipe.exposure_ev == 1.5
            assert p_warm.recipe.shadows == 50.0
            assert p_warm.recipe.temp_shift == 35.0
            assert p_warm.recipe.straighten_deg == -10.0
            assert p_warm.recipe.crop_x == pytest.approx(0.12)
            assert p_warm.recipe.crop_w == pytest.approx(0.72)
            assert p_warm.recipe.lut_id == "film_portra_subtle"
            assert p_warm.recipe.lut_strength == pytest.approx(0.55)

            p_subtle = by_title["Natural Warmth (Subtle)"]
            assert p_subtle.recipe is not None
            assert p_subtle.recipe.lut_id is None

        # 2. OpenAI-Compatible guided proposal via real OpenAICompatCloudTransport + MockTransport
        captured_openai_bodies: list[dict[str, Any]] = []

        def _openai_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            captured_openai_bodies.append(body)
            content = json.dumps(
                {
                    "options": [
                        {
                            "title": "Fix Indoor Tungsten",
                            "rationale": "Neutralizes warm indoor cast and opens shadowed faces.",
                            "recipe": {
                                "temp_shift": -16.0,
                                "tint": -4.0,
                                "exposure_ev": 0.45,
                                "shadows": 28.0,
                                "highlights": -15.0,
                            },
                        },
                        {
                            "title": "Soft Natural Indoor",
                            "rationale": "Preserves cozy indoor warmth while balancing highlights.",
                            "recipe": {
                                "temp_shift": -6.0,
                                "exposure_ev": 0.25,
                                "shadows": 15.0,
                                "contrast": 8.0,
                            },
                        },
                    ],
                    "cleanup_suggestions": [],
                }
            )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 1100, "completion_tokens": 390},
                },
            )

        openai_client = httpx.Client(transport=httpx.MockTransport(_openai_handler))
        openai_transport = OpenAICompatCloudTransport(
            "sk-fake-openai-compat-key-1234",
            base_url="https://api.example.test/v1",
            http_client=openai_client,
        )

        with db.write_tx() as conn:
            settings_q.patch_settings(
                conn,
                {
                    "cloud_provider": "openai_compat",
                    "openai_compat_base_url": "https://api.example.test/v1",
                    "openai_compat_model": "gpt-4.1-mini",
                },
            )
            ap_oai = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_edit_propose",
                    provider="openai_compat",
                    asset_ids=[asset_id],
                    instruction_prompt="Fix Indoor Lighting",
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )

        res = execute_cloud_job(
            db,
            cfg,
            job_id=ap_oai.job_id,
            job_type="cloud_edit_propose",
            approval_id=ap_oai.approval_id,
            payload={
                "asset_ids": [asset_id],
                "provider": "openai_compat",
                "instruction_prompt": "Fix Indoor Lighting",
            },
            transport=openai_transport,
            use_keyring=False,
        )
        assert len(res["proposal_ids"]) == 2
        assert len(captured_openai_bodies) == 1
        user_msg_content = captured_openai_bodies[0]["messages"][1]["content"]
        assert any(
            isinstance(part, dict)
            and part.get("type") == "text"
            and "Fix Indoor Lighting" in part.get("text", "")
            for part in user_msg_content
        )

        # Verify OpenAI-Compatible usage ledger recorded provider='openai_compat'
        with db.read_conn() as conn:
            ledger = conn.execute(
                "SELECT provider, model_id, status FROM ai_usage_ledger WHERE id = ?",
                (res["usage_ledger_id"],),
            ).fetchone()
            assert ledger is not None
            assert ledger["provider"] == "openai_compat"
            assert ledger["model_id"] == "gpt-4.1-mini"
            assert ledger["status"] == "succeeded"

        # 3. Empty instruction_prompt still produces multiple thoughtful options
        empty_mock = _CaptureCloudTransport(
            json_response={
                "options": [
                    {"title": "Balanced Natural", "rationale": "Clean exposure", "recipe": {"exposure_ev": 0.2}},
                    {"title": "Crisp Monochrome", "rationale": "Classic B&W", "recipe": {"lut_id": "film_trix_bw", "lut_strength": 0.85}},
                ],
                "cleanup_suggestions": [],
            }
        )
        with db.write_tx() as conn:
            ap_auto = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_edit_propose",
                    provider="gemini",
                    asset_ids=[asset_id],
                    instruction_prompt=None,
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
        res_auto = execute_cloud_job(
            db,
            cfg,
            job_id=ap_auto.job_id,
            job_type="cloud_edit_propose",
            approval_id=ap_auto.approval_id,
            payload={"asset_ids": [asset_id]},
            transport=empty_mock,
            use_keyring=False,
        )
        assert len(res_auto["proposal_ids"]) == 2
        assert "2 to 3" in empty_mock.prompts[0]
    finally:
        db.close()


# ============================================================================
# 3. Render & Save Edited Version + EXIF Preservation + Appended Software Tag
# ============================================================================


def test_append_mirrormere_software_idempotency() -> None:
    """Verify append_mirrormere_software handles empty, existing, and idempotent values cleanly."""
    assert append_mirrormere_software(None) == "Mirrormere"
    assert append_mirrormere_software("") == "Mirrormere"
    assert append_mirrormere_software("   ") == "Mirrormere"
    assert append_mirrormere_software("DxO PhotoLab 8") == "DxO PhotoLab 8; Mirrormere"
    assert append_mirrormere_software("DxO PhotoLab 8; Mirrormere") == "DxO PhotoLab 8; Mirrormere"
    assert append_mirrormere_software("mirrormere") == "mirrormere"
    assert append_mirrormere_software("Adobe Lightroom Classic; MIRRORMERE") == "Adobe Lightroom Classic; MIRRORMERE"


def test_render_version_all_destinations_exif_preservation_and_download(tmp_path: Path) -> None:
    """Full end-to-end render-version test on real EXIF JPEG across all 3 destinations + download."""
    app, cfg, db, _lib_id, asset_id, orig_path = _setup_stack(
        tmp_path,
        software="DxO PhotoLab 8",
        creator_tool="DxO PhotoLab 8",
    )
    orig_sha = _sha256_file(orig_path)
    orig_bytes = orig_path.read_bytes()

    # Generate a local subject mask so mask compositing is exercised too
    generate_asset_mask(db, cfg, asset_id, "subject")

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Save rich parametric edit stack (rotation 90, straighten, crop, tone, color, LUT, mask)
            # Original is 400x260 -> rotation_90=90 makes 260x400 -> crop 50%x50% makes ~130x200 (after slight straighten)
            put_res = client.put(
                f"/api/assets/{asset_id}/edits",
                json={
                    "recipe": {
                        "rotation_90": 90,
                        "flip_h": False,
                        "flip_v": False,
                        "straighten_deg": 2.5,
                        "crop_x": 0.10,
                        "crop_y": 0.15,
                        "crop_w": 0.50,
                        "crop_h": 0.50,
                        "exposure_ev": 0.45,
                        "contrast": 14.0,
                        "highlights": -15.0,
                        "shadows": 22.0,
                        "whites": 6.0,
                        "blacks": -4.0,
                        "temp_shift": 12.0,
                        "tint": 3.0,
                        "vibrance": 15.0,
                        "saturation": 5.0,
                        "clarity": 10.0,
                        "lut_id": "film_portra_subtle",
                        "lut_strength": 0.5,
                        "masks": [
                            {
                                "mask_type": "subject",
                                "feather": 6.0,
                                "invert": False,
                                "exposure_ev": 0.2,
                                "contrast": 5.0,
                                "temp_shift": 4.0,
                                "vibrance": 8.0,
                            }
                        ],
                    },
                    "note": "Balanced Festive Candid",
                },
                headers=headers,
            )
            assert put_res.status_code == 200

            # 1. managed_variant on a STRICTLY READ-ONLY original directory (chmod a-w)!
            photos_dir = orig_path.parent
            orig_path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            photos_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
            try:
                r_managed = client.post(
                    f"/api/assets/{asset_id}/render-version",
                    json={
                        "destination": "managed_variant",
                        "format": "jpeg",
                        "quality": 95,
                        "label": "Balanced Festive Candid",
                        "append_mirrormere_exif": True,
                    },
                    headers=headers,
                )
                assert r_managed.status_code == 200, r_managed.text
                m_data = r_managed.json()

                # alongside_original MUST cleanly fail with 403 on read-only folder
                r_ro_sibling = client.post(
                    f"/api/assets/{asset_id}/render-version",
                    json={"destination": "alongside_original", "format": "jpeg"},
                    headers=headers,
                )
                assert r_ro_sibling.status_code == 403
            finally:
                photos_dir.chmod(stat.S_IRWXU)
                orig_path.chmod(stat.S_IRUSR | stat.S_IWUSR)

            assert m_data["destination"] == "managed_variant"
            assert m_data["format"] == "jpeg"
            assert m_data["software_tag"] == "DxO PhotoLab 8; Mirrormere"
            managed_file = Path(m_data["saved_path"])
            assert managed_file.is_file()
            assert managed_file.parent == (cfg.variants_dir / str(asset_id)).resolve()
            assert m_data["byte_size"] == managed_file.stat().st_size

            # Verify dimensions reflect 90deg rotation (portrait!) + straighten inscribed crop + 50% crop
            with Image.open(managed_file) as out_im:
                out_w, out_h = out_im.size
            assert (out_w, out_h) == (m_data["width"], m_data["height"])
            assert out_h > out_w  # 400x260 rotated 90deg -> portrait!
            assert 100 <= out_w <= 135
            assert 160 <= out_h <= 205

            # Verify real exiftool tags on rendered JPEG: EXIF preserved + Software/CreatorTool appended!
            tags = _exiftool_json(managed_file)
            assert tags.get("IFD0:Software") == "DxO PhotoLab 8; Mirrormere"
            assert tags.get("XMP-xmp:CreatorTool") == "DxO PhotoLab 8; Mirrormere"
            assert tags.get("IFD0:Make") == "Sony"
            assert tags.get("IFD0:Model") == "ILCE-7M4"
            assert tags.get("ExifIFD:DateTimeOriginal") == "2025:12:25 18:30:00"
            assert float(tags.get("GPS:GPSLatitude", 0.0)) == pytest.approx(37.7749, abs=0.001)
            assert abs(float(tags.get("GPS:GPSLongitude", 0.0))) == pytest.approx(122.4194, abs=0.001)
            assert int(tags.get("IFD0:Orientation", 0)) == 1
            assert int(tags.get("ExifIFD:ExifImageWidth", 0)) == out_w
            assert int(tags.get("ExifIFD:ExifImageHeight", 0)) == out_h

            # Verify variant appears in GET /api/assets/{id}/edits
            edits_after = client.get(f"/api/assets/{asset_id}/edits").json()
            assert len(edits_after["variants"]) == 1
            v0 = edits_after["variants"][0]
            assert v0["id"] == m_data["variant"]["id"]
            assert v0["variant_type"] == "rendered_export"
            assert v0["status"] == "accepted"
            assert v0["model_id"] == "mirrormere-darkroom"
            assert v0["prompt_text"] == "Balanced Festive Candid"
            assert v0["is_ai_generated"] is False

            # Verify GET /api/variants/{variant_id}/download serves exact bytes as attachment
            dl = client.get(f"/api/variants/{v0['id']}/download")
            assert dl.status_code == 200
            assert "attachment" in dl.headers.get("content-disposition", "").lower()
            assert "holiday_portrait_Mirrormere.jpg" in dl.headers.get("content-disposition", "")
            assert dl.content == managed_file.read_bytes()

            # 2. alongside_original + collision increment (_Mirrormere.jpg -> _Mirrormere_2.jpg)
            r_sib1 = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={
                    "destination": "alongside_original",
                    "format": "jpeg",
                    "quality": 95,
                    "label": "Sibling Copy 1",
                },
                headers=headers,
            )
            assert r_sib1.status_code == 200, r_sib1.text
            sib1_path = Path(r_sib1.json()["saved_path"])
            assert sib1_path == (photos_dir / "holiday_portrait_Mirrormere.jpg").resolve()
            assert sib1_path.is_file()
            sib1_sha = _sha256_file(sib1_path)

            # Verify ingest_asset job enqueued for sibling file
            with db.read_conn() as conn:
                ing_job = conn.execute(
                    "SELECT payload_json FROM jobs WHERE job_type = 'ingest_asset' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                assert ing_job is not None
                assert json.loads(str(ing_job["payload_json"]))["path"] == str(sib1_path)

            r_sib2 = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={
                    "destination": "alongside_original",
                    "format": "jpeg",
                    "quality": 95,
                    "label": "Sibling Copy 2",
                },
                headers=headers,
            )
            assert r_sib2.status_code == 200, r_sib2.text
            sib2_path = Path(r_sib2.json()["saved_path"])
            assert sib2_path == (photos_dir / "holiday_portrait_Mirrormere_2.jpg").resolve()
            assert sib2_path.is_file()
            assert _sha256_file(sib1_path) == sib1_sha  # First sibling untouched!

            # 3. custom_folder with PNG and WebP (auto-creates directory) + append_mirrormere_exif=False
            custom_out_dir = tmp_path / "custom_exports" / "nested_folder"
            r_png = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={
                    "destination": "custom_folder",
                    "format": "png",
                    "export_dir": str(custom_out_dir),
                    "label": "Lossless PNG Export",
                    "append_mirrormere_exif": True,
                },
                headers=headers,
            )
            assert r_png.status_code == 200, r_png.text
            png_path = Path(r_png.json()["saved_path"])
            assert png_path == (custom_out_dir / "holiday_portrait_Mirrormere.png").resolve()
            assert png_path.is_file()
            png_tags = _exiftool_json(png_path)
            assert png_tags.get("IFD0:Software") == "DxO PhotoLab 8; Mirrormere"
            assert png_tags.get("XMP-xmp:CreatorTool") == "DxO PhotoLab 8; Mirrormere"

            r_webp = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={
                    "destination": "custom_folder",
                    "format": "webp",
                    "quality": 95,
                    "export_dir": str(custom_out_dir),
                    "append_mirrormere_exif": False,
                },
                headers=headers,
            )
            assert r_webp.status_code == 200, r_webp.text
            webp_path = Path(r_webp.json()["saved_path"])
            assert webp_path == (custom_out_dir / "holiday_portrait_Mirrormere.webp").resolve()
            assert webp_path.is_file()
            webp_tags = _exiftool_json(webp_path)
            assert webp_tags.get("IFD0:Software") == "DxO PhotoLab 8"
            assert webp_tags.get("IFD0:Make") == "Sony"

            # Verify custom_folder without export_dir fails cleanly with 400
            r_bad_custom = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={"destination": "custom_folder", "format": "jpeg"},
                headers=headers,
            )
            assert r_bad_custom.status_code == 400

            # 4. Verify idempotency & distinct EXIF:Software vs XMP:CreatorTool handling
            distinct_orig = tmp_path / "distinct_tags.jpg"
            _make_rich_jpeg_with_exif(
                distinct_orig,
                size=(120, 80),
                software="DxO PhotoLab 8",
                creator_tool="Adobe Bridge 15",
            )
            distinct_out = tmp_path / "distinct_out.jpg"
            Image.new("RGB", (120, 80), (90, 90, 90)).save(distinct_out, "JPEG", quality=95)
            sw_val = apply_exif_and_software_tag(
                original_path=distinct_orig,
                rendered_path=distinct_out,
                width=120,
                height=80,
                append_mirrormere_exif=True,
            )
            assert sw_val == "DxO PhotoLab 8; Mirrormere"
            d_tags = _exiftool_json(distinct_out)
            assert d_tags.get("IFD0:Software") == "DxO PhotoLab 8; Mirrormere"
            assert d_tags.get("XMP-xmp:CreatorTool") == "Adobe Bridge 15; Mirrormere"

            # Re-running on an input that ALREADY has Mirrormere stays idempotent!
            idemp_out = tmp_path / "idemp_out.jpg"
            Image.new("RGB", (120, 80), (90, 90, 90)).save(idemp_out, "JPEG", quality=95)
            sw_val2 = apply_exif_and_software_tag(
                original_path=distinct_out,
                rendered_path=idemp_out,
                width=120,
                height=80,
                append_mirrormere_exif=True,
            )
            assert sw_val2 == "DxO PhotoLab 8; Mirrormere"
            i_tags = _exiftool_json(idemp_out)
            assert i_tags.get("IFD0:Software") == "DxO PhotoLab 8; Mirrormere"
            assert i_tags.get("XMP-xmp:CreatorTool") == "Adobe Bridge 15; Mirrormere"

            # 5. Final invariant: Original file bytes & SHA-256 are 100% untouched!
            assert orig_path.read_bytes() == orig_bytes
            assert _sha256_file(orig_path) == orig_sha
            assert os.path.exists(orig_path)
    finally:
        db.close()


def test_render_version_replace_original_safety_backup_and_proxy_invalidation(
    tmp_path: Path,
) -> None:
    """Verify replace_original confirmation gate, RAW/HEIC rejection, atomic replace, lossless backup, catalog & proxy refresh."""
    app, cfg, db, lib_id, asset_id, orig_path = _setup_stack(
        tmp_path,
        software="DxO PhotoLab 8",
        creator_tool="DxO PhotoLab 8",
    )
    orig_bytes = orig_path.read_bytes()
    orig_sha = _sha256_file(orig_path)

    # Seed .dng and .heic assets in the same library to verify RAW/HEIC protection
    photos_dir = orig_path.parent
    dng_path = photos_dir / "studio_raw.dng"
    dng_path.write_bytes(b"II*\x00fake-dng-payload")
    heic_path = photos_dir / "iphone_photo.heic"
    heic_path.write_bytes(b"\x00\x00\x00\x18ftypheicfake-heic-payload")

    with db.write_tx() as wconn:
        dng_id = int(
            wconn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns, is_raw,
                    captured_at_utc, captured_year, captured_month, captured_day
                )
                VALUES (?, 'studio_raw.dng', '', 'studio_raw.dng', 'studio_raw', '.dng',
                        'photo', 'image/x-adobe-dng', ?, ?, 1,
                        '2025-12-25T18:30:00Z', 2025, 12, 25)
                RETURNING id
                """,
                (lib_id, dng_path.stat().st_size, dng_path.stat().st_mtime_ns),
            ).fetchone()["id"]
        )
        heic_id = int(
            wconn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns, is_raw,
                    captured_at_utc, captured_year, captured_month, captured_day
                )
                VALUES (?, 'iphone_photo.heic', '', 'iphone_photo.heic', 'iphone_photo', '.heic',
                        'photo', 'image/heic', ?, ?, 0,
                        '2025-12-25T18:30:00Z', 2025, 12, 25)
                RETURNING id
                """,
                (lib_id, heic_path.stat().st_size, heic_path.stat().st_mtime_ns),
            ).fetchone()["id"]
        )

    # Pre-generate all 4 proxy tiers so we can prove stale proxies are invalidated on disk & DB
    stale_proxy_paths: dict[str, Path] = {}
    for tier in PROXY_TIERS:
        p = ensure_proxy(db, cfg, asset_id, tier)
        assert p.is_file()
        stale_proxy_paths[tier] = p

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Rejected with HTTP 400 unless confirm_replace_original=True
            r_unconfirmed = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={"destination": "replace_original", "format": "jpeg"},
                headers=headers,
            )
            assert r_unconfirmed.status_code == 400
            assert "confirm_replace_original" in r_unconfirmed.json()["detail"].lower()
            assert orig_path.read_bytes() == orig_bytes

            # 2. Rejected with HTTP 400 on RAW (.dng) and .heic with clear guidance
            r_dng = client.post(
                f"/api/assets/{dng_id}/render-version",
                json={
                    "destination": "replace_original",
                    "format": "jpeg",
                    "confirm_replace_original": True,
                },
                headers=headers,
            )
            assert r_dng.status_code == 400
            assert "create new file next to original" in r_dng.json()["detail"].lower()

            r_heic = client.post(
                f"/api/assets/{heic_id}/render-version",
                json={
                    "destination": "replace_original",
                    "format": "jpeg",
                    "confirm_replace_original": True,
                },
                headers=headers,
            )
            assert r_heic.status_code == 400
            assert "create new file next to original" in r_heic.json()["detail"].lower()

            # 3. Apply rotation + crop + tone edit so replaced output visibly differs in size & pixels
            put_res = client.put(
                f"/api/assets/{asset_id}/edits",
                json={
                    "recipe": {
                        "rotation_90": 90,
                        "crop_x": 0.1,
                        "crop_y": 0.1,
                        "crop_w": 0.5,
                        "crop_h": 0.5,
                        "exposure_ev": 0.5,
                        "contrast": 12.0,
                    },
                    "note": "Portrait Crop Replace",
                },
                headers=headers,
            )
            assert put_res.status_code == 200

            # 4. Execute replace_original (even passing mismatched format='png' -> matched to JPEG!)
            r_replace = client.post(
                f"/api/assets/{asset_id}/render-version",
                json={
                    "destination": "replace_original",
                    "format": "png",
                    "quality": 95,
                    "label": "Portrait Crop Replace",
                    "append_mirrormere_exif": True,
                    "confirm_replace_original": True,
                },
                headers=headers,
            )
            assert r_replace.status_code == 200, r_replace.text
            data = r_replace.json()

            assert data["destination"] == "replace_original"
            assert data["format"] == "jpeg"
            assert data["filename"] == orig_path.name
            assert data["saved_path"] == str(orig_path.resolve())
            assert data["software_tag"] == "DxO PhotoLab 8; Mirrormere"

            # Verify zero-regret safety backup in <data_dir>/replaced_originals/<asset_id>/
            assert data["backup_path"] is not None
            backup_path = Path(data["backup_path"])
            assert backup_path.is_file()
            assert backup_path.parent == (cfg.data_dir / "replaced_originals" / str(asset_id)).resolve()
            assert backup_path.name == f"{orig_sha[:12]}_{orig_path.name}"
            assert backup_path.read_bytes() == orig_bytes
            assert _sha256_file(backup_path) == orig_sha

            # Verify original file on disk was atomically replaced with valid JPEG & preserved EXIF
            new_bytes = orig_path.read_bytes()
            new_sha = _sha256_file(orig_path)
            assert new_sha != orig_sha
            assert len(new_bytes) == data["byte_size"]
            with Image.open(orig_path) as replaced_im:
                assert replaced_im.format == "JPEG"
                assert replaced_im.size == (data["width"], data["height"])
                assert replaced_im.size == (130, 200)  # 400x260 rotated 90deg -> 260x400 -> 50% crop

            tags = _exiftool_json(orig_path)
            assert tags.get("IFD0:Make") == "Sony"
            assert tags.get("IFD0:Model") == "ILCE-7M4"
            assert tags.get("ExifIFD:DateTimeOriginal") == "2025:12:25 18:30:00"
            assert tags.get("IFD0:Software") == "DxO PhotoLab 8; Mirrormere"
            assert tags.get("XMP-xmp:CreatorTool") == "DxO PhotoLab 8; Mirrormere"

            # Verify assets row updated (sha256, dimensions, file_size, mtime_ns)
            with db.read_conn() as conn:
                a_row = conn.execute(
                    """
                    SELECT file_size, sha256, width, height, mtime_ns, phash_64, dhash_64
                    FROM assets
                    WHERE id = ?
                    """,
                    (asset_id,),
                ).fetchone()
                assert a_row is not None
                assert int(a_row["file_size"]) == orig_path.stat().st_size
                assert str(a_row["sha256"]) == new_sha
                assert int(a_row["width"]) == 130
                assert int(a_row["height"]) == 200
                assert int(a_row["mtime_ns"]) == orig_path.stat().st_mtime_ns
                assert a_row["phash_64"] is None
                assert a_row["dhash_64"] is None

                # Verify stale asset_proxies rows deleted & high-priority thumb_gen enqueued
                proxy_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM asset_proxies WHERE asset_id = ?",
                        (asset_id,),
                    ).fetchone()[0]
                )
                assert proxy_count == 0

                thumb_job = conn.execute(
                    """
                    SELECT lane, job_type, priority, status, payload_json
                    FROM jobs
                    WHERE asset_id = ? AND job_type = 'thumb_gen'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (asset_id,),
                ).fetchone()
                assert thumb_job is not None
                assert thumb_job["lane"] == "thumbs"
                assert int(thumb_job["priority"]) == 10
                assert thumb_job["status"] == "queued"

                # Verify rendered_export variant still recorded cleanly
                v_row = conn.execute(
                    "SELECT variant_type, status FROM asset_variants WHERE id = ?",
                    (data["variant"]["id"],),
                ).fetchone()
                assert v_row is not None
                assert v_row["variant_type"] == "rendered_export"
                assert v_row["status"] == "accepted"

            # Verify all 4 stale cached proxy files were removed from disk
            for tier, p in stale_proxy_paths.items():
                assert not p.exists(), f"Stale proxy {tier} was not removed: {p}"

            # Verify requesting /media/proxy/{asset_id}/micro_320 immediately rebuilds fresh portrait proxy
            proxy_resp = client.get(f"/media/proxy/{asset_id}/micro_320")
            assert proxy_resp.status_code == 200
            assert stale_proxy_paths["micro_320"].is_file()
            with Image.open(stale_proxy_paths["micro_320"]) as fresh_proxy_im:
                assert fresh_proxy_im.height > fresh_proxy_im.width
    finally:
        db.close()


def _reference_apply_parametric_recipe_float32(
    rgb_u8: np.ndarray,
    recipe: ParametricRecipe,
) -> np.ndarray:
    """Naive full-frame float32 reference implementation for strip-chunk equivalence testing."""

    def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
        t = np.clip((x - np.float32(edge0)) / np.float32(max(edge1 - edge0, 1e-6)), 0.0, 1.0)
        return t * t * (np.float32(3.0) - np.float32(2.0) * t)

    work = rgb_u8.astype(np.float32) * np.float32(1.0 / 255.0)
    if abs(recipe.exposure_ev) > 1e-4:
        gain = np.float32(max(0.0625, min(16.0, 2.0 ** float(recipe.exposure_ev))))
        work = work * gain
        if float(gain) > 1.0:
            knee = np.float32(0.62)
            headroom = np.float32(0.38)
            gain_minus_knee = np.float32(max(float(gain) - 0.62, 1e-5))
            gain_minus_one = np.float32(float(gain) - 1.0)
            above = work > knee
            excess = np.maximum(work - knee, np.float32(0.0))
            u = excess / gain_minus_knee
            rolled = knee + excess / (np.float32(1.0) + (gain_minus_one * u) / headroom)
            work = np.where(above, rolled, work)
        work = np.clip(work, 0.0, 1.0)

    warm_shift = float(recipe.temp_shift) / 100.0
    if abs(warm_shift) < 1e-4 and recipe.temperature_k is not None:
        warm_shift = max(-1.0, min(1.0, (float(recipe.temperature_k) - 5500.0) / 4500.0))
    tint_shift = float(recipe.tint) / 100.0
    if abs(warm_shift) > 1e-4 or abs(tint_shift) > 1e-4:
        r_gain = np.float32(max(0.5, 1.0 + 0.16 * warm_shift + 0.07 * tint_shift))
        g_gain = np.float32(max(0.5, 1.0 + 0.02 * warm_shift - 0.14 * tint_shift))
        b_gain = np.float32(max(0.5, 1.0 - 0.16 * warm_shift + 0.07 * tint_shift))
        work[..., 0] = work[..., 0] * r_gain
        work[..., 1] = work[..., 1] * g_gain
        work[..., 2] = work[..., 2] * b_gain
        work = np.clip(work, 0.0, 1.0)

    if abs(recipe.highlights) > 1e-3 or abs(recipe.shadows) > 1e-3:
        luma = (
            np.float32(0.2126) * work[..., 0]
            + np.float32(0.7152) * work[..., 1]
            + np.float32(0.0722) * work[..., 2]
        )
        if abs(recipe.highlights) > 1e-3:
            hi_mask = _smoothstep(0.45, 1.0, luma)[..., None]
            delta_hi = np.float32((float(recipe.highlights) / 100.0) * 0.28) * hi_mask
            work = np.clip(work + delta_hi * (np.float32(1.0) - work * np.float32(0.35)), 0.0, 1.0)
        if abs(recipe.shadows) > 1e-3:
            sh_mask = (np.float32(1.0) - _smoothstep(0.0, 0.55, luma))[..., None]
            delta_sh = np.float32((float(recipe.shadows) / 100.0) * 0.28) * sh_mask
            work = np.clip(
                work + delta_sh * (np.float32(0.25) + np.float32(0.75) * (np.float32(1.0) - luma[..., None])),
                0.0,
                1.0,
            )

    if abs(recipe.whites) > 1e-3 or abs(recipe.blacks) > 1e-3:
        black_pt = np.float32(-(float(recipe.blacks) / 100.0) * 0.12)
        white_pt = np.float32(1.0 - (float(recipe.whites) / 100.0) * 0.12)
        span = np.float32(max(0.15, float(white_pt - black_pt)))
        work = np.clip((work - black_pt) / span, 0.0, 1.0)

    if abs(recipe.contrast) > 1e-3:
        c_raw = max(-1.0, min(1.0, float(recipe.contrast) / 100.0))
        c_factor = np.float32(c_raw * (0.48 if c_raw > 0.0 else 0.88))
        four_c = np.float32(4.0 * float(c_factor))
        work = np.clip(
            work + work * (np.float32(1.0) - work) * (work - np.float32(0.5)) * four_c,
            0.0,
            1.0,
        )

    if abs(recipe.vibrance) > 1e-3:
        v_amt = np.float32(float(recipe.vibrance) / 100.0)
        c_max = np.max(work, axis=2, keepdims=True)
        c_min = np.min(work, axis=2, keepdims=True)
        sat = c_max - c_min
        luma = (
            np.float32(0.2126) * work[..., 0:1]
            + np.float32(0.7152) * work[..., 1:2]
            + np.float32(0.0722) * work[..., 2:3]
        )
        boost = np.float32(1.0) + v_amt * (np.float32(1.0) - np.clip(sat, 0.0, 1.0))
        if float(v_amt) > 0.0:
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (np.float32(1.0) - luma) / np.maximum(hi_diff, np.float32(1e-5)), boost)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), boost)
            boost = np.maximum(np.minimum(boost, np.minimum(hi_cap, lo_cap)), np.float32(1.0))
        work = np.clip(luma + (work - luma) * boost, 0.0, 1.0)

    if abs(recipe.saturation) > 1e-3:
        s_factor = np.float32(max(0.0, 1.0 + float(recipe.saturation) / 100.0))
        luma = (
            np.float32(0.2126) * work[..., 0:1]
            + np.float32(0.7152) * work[..., 1:2]
            + np.float32(0.0722) * work[..., 2:3]
        )
        if float(s_factor) > 1.0:
            c_max = np.max(work, axis=2, keepdims=True)
            c_min = np.min(work, axis=2, keepdims=True)
            sat_map = np.full_like(luma, s_factor)
            hi_diff = c_max - luma
            lo_diff = luma - c_min
            hi_cap = np.where(hi_diff > np.float32(1e-5), (np.float32(1.0) - luma) / np.maximum(hi_diff, np.float32(1e-5)), sat_map)
            lo_cap = np.where(lo_diff > np.float32(1e-5), luma / np.maximum(lo_diff, np.float32(1e-5)), sat_map)
            sat_map = np.maximum(np.minimum(sat_map, np.minimum(hi_cap, lo_cap)), np.float32(1.0))
            work = np.clip(luma + (work - luma) * sat_map, 0.0, 1.0)
        else:
            work = np.clip(luma + (work - luma) * s_factor, 0.0, 1.0)

    if recipe.rotation_90 == 90:
        work = cv2.rotate(work, cv2.ROTATE_90_CLOCKWISE)
    elif recipe.rotation_90 == 180:
        work = cv2.rotate(work, cv2.ROTATE_180)
    elif recipe.rotation_90 == 270:
        work = cv2.rotate(work, cv2.ROTATE_90_COUNTERCLOCKWISE)

    if recipe.flip_h:
        work = np.ascontiguousarray(work[:, ::-1, :])
    if recipe.flip_v:
        work = np.ascontiguousarray(work[::-1, :, :])

    if (
        recipe.crop_x > 1e-5
        or recipe.crop_y > 1e-5
        or recipe.crop_w < (1.0 - 1e-5)
        or recipe.crop_h < (1.0 - 1e-5)
    ):
        h, w = work.shape[:2]
        x1 = max(0, min(w - 1, int(round(float(recipe.crop_x) * w))))
        y1 = max(0, min(h - 1, int(round(float(recipe.crop_y) * h))))
        x2 = max(x1 + 1, min(w, int(round(float(recipe.crop_x + recipe.crop_w) * w))))
        y2 = max(y1 + 1, min(h, int(round(float(recipe.crop_y + recipe.crop_h) * h))))
        work = np.ascontiguousarray(work[y1:y2, x1:x2, :])

    if abs(recipe.clarity) > 1e-4:
        h, w = work.shape[:2]
        sigma = max(2.0, min(h, w) / 40.0)
        blurred = cv2.GaussianBlur(work, (0, 0), sigmaX=sigma)
        luma = (
            np.float32(0.299) * work[..., 0:1]
            + np.float32(0.587) * work[..., 1:2]
            + np.float32(0.114) * work[..., 2:3]
        )
        mid_weight = np.clip(np.float32(4.0) * luma * (np.float32(1.0) - luma), 0.0, 1.0)
        c_amt = np.float32((float(recipe.clarity) / 100.0) * 0.45)
        work = np.clip(work + (work - blurred) * c_amt * mid_weight, 0.0, 1.0)

    if recipe.lut_id and recipe.lut_strength > 1e-4:
        work = apply_lut_to_rgb(work, recipe.lut_id, recipe.lut_strength)

    return np.clip(np.rint(work * np.float32(255.0)), 0.0, 255.0).astype(np.uint8)


def test_strip_chunked_fullres_render_matches_reference_and_stays_fast() -> None:
    """Verify geometry-first strip-chunked renderer matches full-frame reference (tone+color+crop+LUT) & is fast."""
    rng = np.random.default_rng(12345)

    # 1. Exact equivalence for tone + color + rotation + flip + crop (and input immutability)
    src_small = rng.integers(0, 256, size=(320, 480, 3), dtype=np.uint8)
    src_snapshot = src_small.copy()
    recipe_tone_crop = ParametricRecipe(
        exposure_ev=0.45,
        contrast=14.0,
        highlights=-15.0,
        shadows=22.0,
        whites=6.0,
        blacks=-4.0,
        temp_shift=12.0,
        tint=3.0,
        vibrance=15.0,
        saturation=5.0,
        rotation_90=90,
        flip_h=True,
        crop_x=0.10,
        crop_y=0.15,
        crop_w=0.75,
        crop_h=0.70,
    )
    ref_tone = _reference_apply_parametric_recipe_float32(src_small, recipe_tone_crop)
    got_tone = apply_parametric_recipe_fullres(src_small, recipe_tone_crop)
    assert np.array_equal(src_small, src_snapshot)  # Never mutates caller buffer
    assert got_tone.shape == ref_tone.shape and got_tone.dtype == np.uint8
    assert got_tone.flags.c_contiguous
    assert int(np.max(np.abs(ref_tone.astype(np.int16) - got_tone.astype(np.int16)))) <= 1

    # 2. Equivalence with built-in 3D LUT + crop + tone + color + temperature_k fallback
    recipe_lut = ParametricRecipe(
        exposure_ev=-0.25,
        contrast=12.0,
        highlights=-18.0,
        shadows=24.0,
        whites=8.0,
        blacks=-6.0,
        temperature_k=6700,
        tint=-5.0,
        vibrance=18.0,
        saturation=-8.0,
        crop_x=0.08,
        crop_y=0.12,
        crop_w=0.80,
        crop_h=0.76,
        lut_id="film_portra_subtle",
        lut_strength=0.65,
    )
    ref_lut = _reference_apply_parametric_recipe_float32(src_small, recipe_lut)
    got_lut = apply_parametric_recipe_fullres(src_small, recipe_lut)
    assert got_lut.shape == ref_lut.shape
    diff_lut = np.abs(ref_lut.astype(np.int16) - got_lut.astype(np.int16))
    assert int(diff_lut.max()) <= 2
    assert float(diff_lut.mean()) < 0.35

    # 3. Clarity equivalence + tiny clarity (<= 1e-4) skipped cleanly
    recipe_clarity = recipe_lut.model_copy(update={"clarity": 18.0})
    ref_cl = _reference_apply_parametric_recipe_float32(src_small, recipe_clarity)
    got_cl = apply_parametric_recipe_fullres(src_small, recipe_clarity)
    diff_cl = np.abs(ref_cl.astype(np.int16) - got_cl.astype(np.int16))
    assert int(diff_cl.max()) <= 3
    assert float(diff_cl.mean()) < 0.5

    got_no_cl = apply_parametric_recipe_fullres(src_small, ParametricRecipe(clarity=0.0))
    got_eps_cl = apply_parametric_recipe_fullres(src_small, ParametricRecipe(clarity=5e-5))
    assert np.array_equal(got_no_cl, src_small)
    assert np.array_equal(got_eps_cl, src_small)

    # 4. Multi-strip parallel path (> 1 MP) matches reference and stays fast
    src_large = rng.integers(0, 256, size=(1200, 1600, 3), dtype=np.uint8)
    recipe_multi = ParametricRecipe(
        exposure_ev=0.35,
        contrast=10.0,
        highlights=-12.0,
        shadows=18.0,
        whites=5.0,
        blacks=-5.0,
        temp_shift=10.0,
        tint=4.0,
        vibrance=14.0,
        saturation=6.0,
        crop_x=0.05,
        crop_y=0.05,
        crop_w=0.90,
        crop_h=0.90,
        lut_id="film_classic_chrome",
        lut_strength=0.70,
    )
    t0 = time.perf_counter()
    got_large = apply_parametric_recipe_fullres(src_large, recipe_multi)
    elapsed_sec = time.perf_counter() - t0
    ref_large = _reference_apply_parametric_recipe_float32(src_large, recipe_multi)
    diff_large = np.abs(ref_large.astype(np.int16) - got_large.astype(np.int16))
    assert got_large.shape == ref_large.shape
    # 32^3 OKLab constant-lightness gamut projection has steep slope at extreme cube corners
    # (e.g. pure saturated yellow), so +/-0.5 uint8 pre-LUT quantization can amplify up to ~7 levels
    # on <0.3% of random-noise pixels while mean drift stays < 0.35 and 99.5%+ stay <= 2.
    assert float(diff_large.mean()) < 0.35
    assert int(np.percentile(diff_large, 99.5)) <= 2
    assert int(diff_large.max()) <= 8
    assert elapsed_sec < 2.5  # Generous CI guard; typical is <0.10s for ~1.9MP
