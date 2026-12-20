"""Unit and pipeline tests for VlmPhotoAnalysis schema hardening and VLM payload normalization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.models import (
    CloudApproveRequest,
    VlmInferredLocation,
    VlmPhotoAnalysis,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import CloudJsonResponse
from mirrormere.worker.queue import run_worker_once


def _base_vlm_dict(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scene_summary": "A sunlit gallery wall with framed prints.",
        "tags": ["gallery", "art", "interior"],
        "subjects": ["framed prints"],
        "setting": "indoor",
        "lighting": "daylight",
        "mood": ["calm"],
        "dominant_colors": ["white", "oak"],
        "quality": {
            "sharpness": "sharp",
            "exposure": "balanced",
            "framing": "strong",
            "is_screenshot_or_doc": False,
            "aesthetic_tier": 4,
        },
        "ocr_text": None,
        "inferred_location": None,
    }
    payload.update(overrides)
    return payload


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
    )
    cfg.ensure_directories()
    return cfg


def _seed_single_photo(db: Database, photos_dir: Path, filename: str = "fire_sign.jpg") -> int:
    photos_dir.mkdir(parents=True, exist_ok=True)
    img_path = photos_dir / filename
    Image.new("RGB", (1200, 900), (180, 70, 55)).save(img_path, format="JPEG", quality=90)
    st = img_path.stat()
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Schema Hardening Lib", str(photos_dir)),
            ).fetchone()["id"]
        )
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
                VALUES (?, ?, '', ?, ?, '.jpg', 'photo', 'image/jpeg', ?, ?, 1200, 900, 1.3333,
                        '2025-07-04T14:00:00.000Z', 2025, 7, 4, 0, 'active')
                RETURNING id
                """,
                (lib_id, filename, filename, Path(filename).stem, st.st_size, st.st_mtime_ns),
            ).fetchone()["id"]
        )
    return aid


class _StaticCloudTransport:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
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
                "image_count": len(images),
                "response_schema": response_schema,
            }
        )
        return CloudJsonResponse(
            data=self.payload,
            input_tokens=900,
            output_tokens=310,
            http_status=200,
        )


# ============================================================================
# 1. Direct VlmPhotoAnalysis / VlmInferredLocation / VlmQuality unit tests
# ============================================================================


def test_ocr_text_accepts_long_notice_and_truncates_over_2000() -> None:
    # 450+ char fire safety notice should be preserved intact
    fire_notice = (
        "IN CASE OF FIRE: DO NOT USE ELEVATORS. "
        "Sound the nearest manual pull station immediately and alert all occupants on this floor. "
        "Proceed calmly to the closest enclosed stairwell marked EXIT and descend to ground level. "
        "Close all doors behind you to slow smoke spread, remain low beneath smoke layers, "
        "and assemble at the designated outdoor muster point across Main Street. "
        "Do not re-enter the building until cleared by the fire department incident commander."
    )
    assert 400 < len(fire_notice) < 2000

    parsed = VlmPhotoAnalysis.model_validate(_base_vlm_dict(ocr_text=f"  {fire_notice}  "))
    assert parsed.ocr_text == fire_notice

    # > 2000 chars gracefully truncated instead of raising ValidationError
    huge_ocr = "NOTICE LINE " * 250  # 3000 chars
    parsed_huge = VlmPhotoAnalysis.model_validate(_base_vlm_dict(ocr_text=huge_ocr))
    assert parsed_huge.ocr_text is not None
    assert len(parsed_huge.ocr_text) <= 2000
    assert parsed_huge.ocr_text.startswith("NOTICE LINE")

    # Empty / whitespace-only OCR normalizes to None
    assert VlmPhotoAnalysis.model_validate(_base_vlm_dict(ocr_text="   \n\t  ")).ocr_text is None
    assert VlmPhotoAnalysis.model_validate(_base_vlm_dict(ocr_text="")).ocr_text is None

    # Schema advertised to llama-server / cloud providers matches generous 2000-char limit
    schema = VlmPhotoAnalysis.response_format_for_llama()["json_schema"]["schema"]
    assert schema["properties"]["ocr_text"]["maxLength"] == 2000
    assert schema["properties"]["scene_summary"]["maxLength"] == 600


def test_list_dedupe_truncation_and_scene_summary_clamping() -> None:
    long_summary = "A vivid panoramic mountain scene. " * 25  # 850 chars
    raw_tags = [
        "  Mountains ",
        "mountains",
        "",
        "   ",
        *[f"tag_{i}" for i in range(1, 22)],
    ]
    raw_subjects = ["Hiker", "hiker", " ", *[f"subj_{i}" for i in range(1, 14)]]
    raw_mood = ["Serene", "serene", "warm", "nostalgic", "epic", "bright"]
    raw_colors = ["Amber", "amber", "slate", "gold", "indigo", "crimson"]

    parsed = VlmPhotoAnalysis.model_validate(
        _base_vlm_dict(
            scene_summary=long_summary,
            tags=raw_tags,
            subjects=raw_subjects,
            mood=raw_mood,
            dominant_colors=raw_colors,
        )
    )
    assert len(parsed.scene_summary) <= 600
    assert len(parsed.tags) == 15
    assert parsed.tags[0] == "Mountains"
    assert len({t.casefold() for t in parsed.tags}) == 15
    assert len(parsed.subjects) == 10
    assert parsed.subjects[0] == "Hiker"
    assert parsed.mood == ["Serene", "warm", "nostalgic", "epic"]
    assert parsed.dominant_colors == ["Amber", "slate", "gold", "indigo"]


def test_enum_normalization_and_direct_strictness_preserved() -> None:
    parsed = VlmPhotoAnalysis.model_validate(
        _base_vlm_dict(
            setting="INDOOR",
            lighting="Natural",
            quality={
                "sharpness": "Slightly-Soft",
                "exposure": "HIGH CONTRAST",
                "framing": "Clipped Subject",
                "is_screenshot_or_doc": True,
                "aesthetic_tier": 3,
            },
        )
    )
    assert parsed.setting == "indoor"
    assert parsed.lighting == "daylight"
    assert parsed.quality.sharpness == "slightly_soft"
    assert parsed.quality.exposure == "high_contrast"
    assert parsed.quality.framing == "clipped_subject"

    # Direct model_validate still preserves extra="forbid" and tags min_length=1
    with pytest.raises(ValidationError):
        VlmPhotoAnalysis.model_validate(_base_vlm_dict(unexpected_extra_field="boom"))
    with pytest.raises(ValidationError):
        VlmPhotoAnalysis.model_validate(_base_vlm_dict(tags=["   ", ""]))
    with pytest.raises(ValidationError):
        VlmPhotoAnalysis.model_validate(_base_vlm_dict(setting="totally_invalid_setting"))


def test_inferred_location_clamping_truncation_and_empty_dict_to_none() -> None:
    # Empty dict or all-blank dict converts cleanly to None
    assert VlmPhotoAnalysis.model_validate(_base_vlm_dict(inferred_location={})).inferred_location is None
    assert (
        VlmPhotoAnalysis.model_validate(
            _base_vlm_dict(
                inferred_location={
                    "landmark": "  ",
                    "city": None,
                    "region": "",
                    "country": None,
                    "confidence": 0.0,
                    "visual_cues": "   ",
                }
            )
        ).inferred_location
        is None
    )

    # Confidence clamped to [0.0, 1.0] and overlong visual_cues/landmark truncated
    loc_hi = VlmInferredLocation.model_validate(
        {
            "landmark": "L" * 260,
            "city": "Zurich",
            "region": "  ",
            "country": "Switzerland",
            "confidence": 1.42,
            "visual_cues": "V" * 500,
        }
    )
    assert loc_hi.confidence == 1.0
    assert loc_hi.landmark is not None and len(loc_hi.landmark) == 200
    assert loc_hi.region is None
    assert len(loc_hi.visual_cues) == 320

    loc_lo = VlmInferredLocation.model_validate(
        {
            "landmark": None,
            "city": "Oslo",
            "region": None,
            "country": "Norway",
            "confidence": -0.25,
            "visual_cues": "Fjord waterfront",
        }
    )
    assert loc_lo.confidence == 0.0


def test_from_vlm_payload_strips_extras_and_handles_empty_tags() -> None:
    quirky = _base_vlm_dict(
        tags=["  ", ""],
        setting="UNKNOWN_WEIRD_SETTING",
        lighting="MYSTERY_LIGHT",
        extra_provider_key="ignore-me",
        quality={
            "sharpness": "VERY SHARP",
            "exposure": "normal",
            "framing": "unknown_framing",
            "is_screenshot_or_doc": False,
            "aesthetic_tier": 9,
            "extra_quality_note": "ignore-me-too",
        },
        inferred_location={
            "landmark": "Big Ben",
            "city": "London",
            "region": "England",
            "country": "United Kingdom",
            "confidence": 1.3,
            "visual_cues": "Clock tower facade",
            "extra_loc_key": "strip-me",
        },
    )
    parsed = VlmPhotoAnalysis.from_vlm_payload(quirky)
    assert parsed.tags == ["photo"]
    assert parsed.setting == "other"
    assert parsed.lighting == "daylight"
    assert parsed.quality.sharpness == "sharp"
    assert parsed.quality.exposure == "balanced"
    assert parsed.quality.framing == "adequate"
    assert parsed.quality.aesthetic_tier == 5
    assert parsed.inferred_location is not None
    assert parsed.inferred_location.confidence == 1.0


# ============================================================================
# 2. End-to-end cloud_vlm_tag and vlm_local pipeline hardening tests
# ============================================================================


def test_cloud_vlm_tag_normalizes_long_ocr_overlong_lists_and_case_enums(tmp_path: Path) -> None:
    """cloud_vlm_tag accepts 450-char OCR, >15 tags, >10 subjects, >4 moods/colors, and uppercase enums."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        aid = _seed_single_photo(db, tmp_path / "photos", "emergency_sign.jpg")
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyHardeningTestKey0000000000001234",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        fire_notice = (
            "FIRE EMERGENCY PROCEDURE - FLOOR 12: "
            "If you discover fire or smell smoke, activate the nearest red fire alarm pull station "
            "located beside Stairwell A or Stairwell B. Call emergency services from a safe location. "
            "Evacuate immediately using the stairs; elevators automatically recall to the lobby during alarms. "
            "Assist visitors requiring mobility aid to the designated area of refuge inside Stairwell A "
            "and notify responding firefighters of their location immediately."
        )
        assert len(fire_notice) > 400

        quirky_response = {
            "scene_summary": "Close-up of a red-and-white framed emergency fire notice posted on a corridor wall. " * 10,
            "tags": ["Fire Safety", "fire safety", "sign", *[f"extra_tag_{i}" for i in range(1, 20)]],
            "subjects": ["fire notice", "corridor wall", *[f"subject_{i}" for i in range(1, 14)]],
            "setting": "INDOOR",
            "lighting": "Natural",
            "mood": ["Informative", "urgent", "clinical", "clear", "serious", "formal"],
            "dominant_colors": ["red", "white", "black", "gray", "beige", "silver"],
            "quality": {
                "sharpness": "SHARP",
                "exposure": "Balanced",
                "framing": "GOOD",
                "is_screenshot_or_doc": True,
                "aesthetic_tier": 6,
                "provider_score": 0.99,
            },
            "ocr_text": fire_notice,
            "inferred_location": {
                "landmark": "",
                "city": None,
                "region": None,
                "country": None,
                "confidence": 0.0,
                "visual_cues": "",
            },
            "objects": ["wall_sign"],
        }

        with db.write_tx() as conn:
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=[aid],
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            assert approval.enqueued_count == 1

        transport = _StaticCloudTransport(quirky_response)
        processed = run_worker_once(
            db,
            cfg,
            lanes=("cloud_optin",),
            max_jobs=5,
            cloud_transport=transport,
        )
        assert processed == 1
        assert len(transport.calls) == 1
        assert transport.calls[0]["response_schema"]["properties"]["ocr_text"]["maxLength"] == 2000

        with db.read_conn() as rconn:
            job = rconn.execute(
                "SELECT status, error_code, last_error FROM jobs WHERE job_type = 'cloud_vlm_tag'"
            ).fetchone()
            assert job is not None
            assert job["status"] == "succeeded", f"Unexpected failure: {job['last_error']}"

            ann = rconn.execute(
                """
                SELECT scene_summary, tags_json, subjects_json, setting, lighting,
                       mood_json, dominant_colors_json, ocr_text, inferred_location_json,
                       quality_sharpness, quality_exposure, quality_framing, aesthetic_tier
                FROM vlm_annotations
                WHERE asset_id = ? AND is_active = 1
                """,
                (aid,),
            ).fetchone()
            assert ann is not None
            assert len(ann["scene_summary"]) <= 600
            assert len(json.loads(ann["tags_json"])) == 15
            assert len(json.loads(ann["subjects_json"])) == 10
            assert len(json.loads(ann["mood_json"])) == 4
            assert len(json.loads(ann["dominant_colors_json"])) == 4
            assert ann["setting"] == "indoor"
            assert ann["lighting"] == "daylight"
            assert ann["quality_sharpness"] == "sharp"
            assert ann["quality_exposure"] == "balanced"
            assert ann["quality_framing"] == "strong"
            assert ann["aesthetic_tier"] == 5
            assert ann["ocr_text"] == fire_notice
            assert ann["inferred_location_json"] is None

            sdoc = rconn.execute(
                "SELECT ocr_text FROM asset_search_docs WHERE asset_id = ?", (aid,)
            ).fetchone()
            assert sdoc is not None and "FIRE EMERGENCY PROCEDURE" in sdoc["ocr_text"]
    finally:
        db.close()


def test_vlm_local_handler_uses_hardened_payload_parsing(tmp_path: Path) -> None:
    """Local llama-server vlm_tag handler also normalizes >200-char OCR and extra keys."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        aid = _seed_single_photo(db, tmp_path / "photos", "menu_board.jpg")
        long_menu = "DAILY SPECIALS: " + ("Roasted Tomato Soup $9 | Grilled Salmon $24 | " * 12)
        assert len(long_menu) > 400

        local_payload = _base_vlm_dict(
            setting="Indoor",
            lighting="Natural",
            ocr_text=long_menu,
            extra_local_field="harmless",
        )

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "qwen2.5-vl-7b",
                                "status": {"value": "loaded"},
                                "meta": {"n_ctx_train": 32768},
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
                        "choices": [{"message": {"content": json.dumps(local_payload)}}],
                        "usage": {"prompt_tokens": 500, "completion_tokens": 180},
                    },
                )
            return httpx.Response(404)

        client = httpx.Client(transport=httpx.MockTransport(_handler))
        try:
            with db.write_tx() as wconn:
                jobs_q.enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_hardening:{aid}",
                    asset_id=aid,
                )
            assert run_worker_once(db, cfg, lanes=("vlm_local",), http_client=client) == 1
        finally:
            client.close()

        with db.read_conn() as rconn:
            ann = rconn.execute(
                "SELECT setting, lighting, ocr_text FROM vlm_annotations WHERE asset_id = ? AND is_active = 1",
                (aid,),
            ).fetchone()
            assert ann is not None
            assert ann["setting"] == "indoor"
            assert ann["lighting"] == "daylight"
            assert ann["ocr_text"] == long_menu.strip()
    finally:
        db.close()


def test_retry_dead_letter_reopens_unexpired_consumed_cloud_approval(tmp_path: Path) -> None:
    """Retrying a dead-letter cloud job re-opens an unexpired consumed approval (but never expired ones)."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    try:
        db.migrate(backups_dir=cfg.backups_dir)
        aid = _seed_single_photo(db, tmp_path / "photos", "retry_sign.jpg")
        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyRetryApprovalTestKey000000000001",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        with db.write_tx() as conn:
            approval = edits_q.create_cloud_approval_and_job(
                conn,
                CloudApproveRequest(
                    operation_type="cloud_vlm_tag",
                    provider="gemini",
                    asset_ids=[aid],
                    user_confirmed=True,
                    sync_execute=False,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
            job_row = conn.execute(
                "SELECT id FROM jobs WHERE approval_id = ?", (approval.approval_id,)
            ).fetchone()
            assert job_row is not None
            jid = int(job_row["id"])
            # Simulate batch siblings finishing & consuming the approval while this job hit dead_letter
            conn.execute(
                "UPDATE jobs SET status = 'dead_letter', attempts = 2, error_code = 'HANDLER_ERROR' WHERE id = ?",
                (jid,),
            )
            conn.execute(
                "UPDATE ai_approvals SET status = 'consumed' WHERE id = ?",
                (approval.approval_id,),
            )

            assert jobs_q.retry_dead_letter_job(conn, jid) is True
            ap_status = conn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (approval.approval_id,)
            ).fetchone()["status"]
            assert ap_status == "approved"

        transport = _StaticCloudTransport(_base_vlm_dict(ocr_text="X" * 350))
        assert (
            run_worker_once(db, cfg, lanes=("cloud_optin",), max_jobs=5, cloud_transport=transport)
            == 1
        )
        with db.read_conn() as rconn:
            assert (
                rconn.execute("SELECT status FROM jobs WHERE id = ?", (jid,)).fetchone()["status"]
                == "succeeded"
            )
            assert (
                rconn.execute(
                    "SELECT status FROM ai_approvals WHERE id = ?", (approval.approval_id,)
                ).fetchone()["status"]
                == "consumed"
            )

        # Verify expired consumed approvals are NEVER re-opened on retry
        with db.write_tx() as conn:
            conn.execute("UPDATE jobs SET status = 'dead_letter' WHERE id = ?", (jid,))
            conn.execute(
                "UPDATE ai_approvals SET status = 'consumed', expires_at = '2020-01-01T00:00:00.000Z' WHERE id = ?",
                (approval.approval_id,),
            )
            assert jobs_q.retry_dead_letter_job(conn, jid) is True
            ap_expired = conn.execute(
                "SELECT status FROM ai_approvals WHERE id = ?", (approval.approval_id,)
            ).fetchone()["status"]
            assert ap_expired == "consumed"
    finally:
        db.close()
