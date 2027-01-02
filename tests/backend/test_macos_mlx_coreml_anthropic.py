"""Tests for macOS Apple Silicon CoreML denoise, MLX-Serve VLM compatibility, and native Anthropic Claude provider."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.routes.settings import _model_is_vision
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.imaging import raw_denoise
from mirrormere.worker.gpu_client import (
    default_gpu_worker_concurrency,
    detect_local_gpu_capabilities,
)
from mirrormere.worker.handlers.cloud_gemini import (
    AnthropicCloudTransport,
    build_cloud_transport,
    list_cloud_models,
)
from mirrormere.worker.handlers.vlm_local import (
    _is_model_vision,
    probe_llama_server,
    process_vlm_tag,
)


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_db(tmp_path: Path) -> tuple[BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return cfg, db


# ============================================================================
# 1. MLX-Serve Local VLM Compatibility
# ============================================================================


def test_mlx_serve_top_level_input_modalities_detection() -> None:
    """Top-level input_modalities from mlx-serve accurately distinguishes text-only vs vision models."""
    mlx_text_only = {
        "id": "lmstudio-community/Qwen3.5-9B-MLX-4bit",
        "owned_by": "mlx-serve",
        "loaded": False,
        "capabilities": ["chat", "tool_use", "streaming", "json_schema"],
        "input_modalities": ["text"],
    }
    mlx_vision = {
        "id": "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
        "owned_by": "mlx-serve",
        "loaded": True,
        "capabilities": ["chat", "streaming", "json_schema"],
        "input_modalities": ["text", "image"],
    }

    # Previously qwen3.5 name hint falsely marked text-only mlx-serve models as vision!
    assert _is_model_vision(mlx_text_only, mlx_text_only["id"]) is False
    assert _model_is_vision(mlx_text_only) is False

    assert _is_model_vision(mlx_vision, mlx_vision["id"]) is True
    assert _model_is_vision(mlx_vision) is True


def test_mlx_serve_probe_and_400_payload_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """process_vlm_tag retries cleanly when a local server rejects chat_template_kwargs/json_schema with 400."""
    cfg, db = _make_db(tmp_path)
    try:
        img_path = tmp_path / "photo.jpg"
        from PIL import Image

        Image.new("RGB", (64, 64), color=(120, 150, 200)).save(img_path, format="JPEG")

        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('Test', ?) RETURNING id",
                    (str(tmp_path),),
                ).fetchone()["id"]
            )
            asset_id = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext, media_type,
                        mime_type, file_size, mtime_ns, width, height, aspect_ratio,
                        captured_at_utc, captured_year, captured_month, captured_day, has_gps, status
                    )
                    VALUES (?, 'photo.jpg', '', 'photo.jpg', 'photo', '.jpg', 'photo',
                            'image/jpeg', 1024, 1, 64, 64, 1.0,
                            '2026-06-15T12:00:00Z', 2026, 6, 15, 0, 'active')
                    RETURNING id
                    """,
                    (lib_id,),
                ).fetchone()["id"]
            )
            settings_q.patch_settings(
                conn,
                {
                    "vlm_base_url": "http://127.0.0.1:11234",
                    "vlm_allow_model_swap": "true",
                },
            )

        monkeypatch.setattr(
            "mirrormere.worker.handlers.vlm_local.ensure_proxy",
            lambda _db, _cfg, _aid, _tier: img_path,
        )

        seen_bodies: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "data": [
                            {
                                "id": "mlx-community/Qwen2.5-VL-7B-4bit",
                                "loaded": True,
                                "input_modalities": ["text", "image"],
                            }
                        ],
                    },
                )
            if request.url.path == "/slots":
                return httpx.Response(404, text="Not Found")
            if request.url.path == "/v1/chat/completions":
                body = json.loads(request.content.decode("utf-8"))
                seen_bodies.append(body)
                # Reject chat_template_kwargs and json_schema on first two attempts, accept json_object on 3rd
                if "chat_template_kwargs" in body:
                    return httpx.Response(400, json={"error": "unknown field chat_template_kwargs"})
                if (body.get("response_format") or {}).get("type") == "json_schema":
                    return httpx.Response(422, json={"error": "json_schema unsupported"})
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "scene_summary": "A blue sky test photo",
                                            "tags": ["sky", "blue", "test"],
                                            "subjects": ["sky"],
                                            "setting": "outdoors",
                                            "lighting": "daylight",
                                            "mood": ["calm"],
                                            "dominant_colors": ["blue"],
                                            "ocr_text": None,
                                            "inferred_location": None,
                                            "quality": {
                                                "sharpness": "sharp",
                                                "exposure": "balanced",
                                                "framing": "strong",
                                                "is_screenshot_or_doc": False,
                                                "aesthetic_tier": "good",
                                            },
                                        }
                                    )
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 45},
                    },
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        with httpx.Client(transport=transport) as client:
            probe = probe_llama_server("http://127.0.0.1:11234", client=client)
            assert probe.reachable is True
            assert len(probe.models) == 1
            assert probe.models[0].is_vision is True

            ann_id = process_vlm_tag(db, cfg, asset_id, http_client=client)
            assert ann_id > 0

        assert len(seen_bodies) == 3
        assert "chat_template_kwargs" in seen_bodies[0]
        assert "chat_template_kwargs" not in seen_bodies[1]
        assert seen_bodies[2]["response_format"] == {"type": "json_object"}
    finally:
        db.close()


# ============================================================================
# 2. Apple Silicon CoreML Acceleration
# ============================================================================


def test_select_onnx_providers_coreml_and_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """CoreMLExecutionProvider is selected on macOS when CUDA is absent and respects MIRRORMERE_COREML=0."""
    import onnxruntime as ort

    monkeypatch.setattr(
        ort,
        "get_available_providers",
        lambda: ["CoreMLExecutionProvider", "CPUExecutionProvider"],
    )
    monkeypatch.delenv("MIRRORMERE_COREML", raising=False)

    providers, planned = raw_denoise._select_onnx_providers("auto")
    assert planned == "coreml"
    assert isinstance(providers[0], tuple)
    assert providers[0][0] == "CoreMLExecutionProvider"
    assert providers[1] == "CPUExecutionProvider"

    # Explicit opt-out falls back cleanly to CPU
    monkeypatch.setenv("MIRRORMERE_COREML", "0")
    providers_off, planned_off = raw_denoise._select_onnx_providers("auto")
    assert planned_off == "cpu"
    assert providers_off == ["CPUExecutionProvider"]

    # Explicit CPU device always uses CPU
    monkeypatch.delenv("MIRRORMERE_COREML", raising=False)
    providers_cpu, planned_cpu = raw_denoise._select_onnx_providers("cpu")
    assert planned_cpu == "cpu"
    assert providers_cpu == ["CPUExecutionProvider"]


def test_gpu_worker_concurrency_with_coreml(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIRRORMERE_GPU_CONCURRENCY", raising=False)
    monkeypatch.setattr("mirrormere.worker.gpu_client._detect_host_ram_gib", lambda: 24.0)
    monkeypatch.setattr("os.cpu_count", lambda: 12)

    assert default_gpu_worker_concurrency(cuda_available=False, coreml_available=True) == 2
    assert default_gpu_worker_concurrency(cuda_available=False, coreml_available=False) == 1
    assert default_gpu_worker_concurrency(cuda_available=True, coreml_available=False) == 4


def test_detect_local_gpu_capabilities_reports_coreml_key(tmp_path: Path) -> None:
    caps = detect_local_gpu_capabilities(tmp_path)
    assert "coreml_available" in caps
    assert isinstance(caps["coreml_available"], bool)
    assert "providers" in caps


# ============================================================================
# 3. Native Anthropic Claude Cloud Provider
# ============================================================================


def test_anthropic_transport_tool_use_and_fallback() -> None:
    """AnthropicCloudTransport sends x-api-key + base64 images, uses tool_use, and falls back on 400."""
    requests_seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-api-key") == "sk-ant-test-key"
        assert request.headers.get("anthropic-version") == "2023-06-01"

        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "claude-sonnet-4-6", "display_name": "Claude Sonnet 4.6"},
                        {"id": "claude-haiku-4-5", "display_name": "Claude Haiku 4.5"},
                    ]
                },
            )
        if request.url.path == "/v1/messages":
            body = json.loads(request.content.decode("utf-8"))
            requests_seen.append(body)
            if "tools" in body and len(requests_seen) == 1:
                return httpx.Response(
                    200,
                    json={
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": "emit_structured_response",
                                "input": {"scene_summary": "Golden hour coast", "rating": 5},
                            }
                        ],
                        "usage": {"input_tokens": 1200, "output_tokens": 80},
                    },
                )
            # Second test call: reject tools with 400 to exercise text JSON fallback
            if "tools" in body:
                return httpx.Response(400, json={"error": {"message": "schema unsupported"}})
            return httpx.Response(
                200,
                json={
                    "content": [
                        {"type": "text", "text": '{"scene_summary": "Fallback JSON", "rating": 4}'}
                    ],
                    "usage": {"input_tokens": 900, "output_tokens": 50},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        transport = build_cloud_transport("anthropic", "sk-ant-test-key", http_client=client)
        assert isinstance(transport, AnthropicCloudTransport)

        valid, msg = transport.test_key()
        assert valid is True
        assert "2 models" in msg

        models = list_cloud_models("anthropic", "sk-ant-test-key", transport=transport)
        assert [m["id"] for m in models] == ["claude-sonnet-4-6", "claude-haiku-4-5"]
        assert all(m["supports_vision"] is True and m["supports_image_gen"] is False for m in models)

        # Tool-use structured JSON path
        res1 = transport.generate_json(
            "claude-sonnet-4-6",
            "Analyze this photo.",
            [(b"\xff\xd8\xff", "image/jpeg")],
            {"type": "object", "properties": {"scene_summary": {"type": "string"}}},
        )
        assert res1.data == {"scene_summary": "Golden hour coast", "rating": 5}
        assert res1.input_tokens == 1200
        assert res1.output_tokens == 80
        # Verify base64 image block shape
        first_msg_content = requests_seen[0]["messages"][0]["content"]
        assert first_msg_content[0]["type"] == "image"
        assert first_msg_content[0]["source"]["type"] == "base64"
        assert first_msg_content[0]["source"]["media_type"] == "image/jpeg"

        # 400 -> plain text JSON fallback path
        res2 = transport.generate_json(
            "claude-haiku-4-5",
            "Analyze this photo.",
            [],
            {"type": "object"},
        )
        assert res2.data == {"scene_summary": "Fallback JSON", "rating": 4}
        assert res2.input_tokens == 900

        with pytest.raises(edits_q.CloudGuardrailError, match="Nano Banana"):
            transport.generate_image_cleanup("claude-sonnet-4-6", "clean", b"123", "image/jpeg", "2K")


def test_anthropic_settings_routing_pricing_and_secret_endpoints(tmp_path: Path) -> None:
    """Anthropic provider works end-to-end across settings API, secret storage, pricing, and cloud estimate."""
    cfg = _make_config(tmp_path)
    app = create_app(
        config=cfg,
        csrf_token="test-csrf-token",
        allow_test_hosts=True,
        use_keyring=False,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        probe_llama_in_status=False,
    )
    headers = {"X-Mirrormere-CSRF": "test-csrf-token"}
    with TestClient(app) as client:
        # Store Anthropic API key via write-only endpoint
        put_resp = client.put(
            "/api/settings/secrets/anthropic-api-key",
            json={"api_key": "sk-ant-api03-secret-9999"},
            headers=headers,
        )
        assert put_resp.status_code == 200
        assert put_resp.json() == {"configured": True, "hint": "...9999"}

        # Patch per-task routing and Anthropic models
        patch_resp = client.patch(
            "/api/settings",
            json={
                "updates": {
                    "cloud_provider": "anthropic",
                    "cloud_provider_tagging": "anthropic",
                    "cloud_provider_reasoning": "anthropic",
                    "anthropic_model": "claude-haiku-4-5",
                    "anthropic_reasoning_model": "claude-sonnet-4-6",
                }
            },
            headers=headers,
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()["settings"]
        assert patched["cloud_provider"] == "anthropic"
        assert patched["anthropic_model"] == "claude-haiku-4-5"
        assert patched["anthropic_reasoning_model"] == "claude-sonnet-4-6"

        # Settings response includes masked secret status, never plaintext
        get_resp = client.get("/api/settings")
        assert get_resp.status_code == 200
        body = get_resp.json()
        assert body["secrets"]["anthropic_api_key"] == {"configured": True, "hint": "...9999"}
        assert "sk-ant-api03-secret-9999" not in json.dumps(body)

        # Estimate cloud_ask with Anthropic provider resolves Sonnet + accurate pricing + configured key
        est_resp = client.post(
            "/api/cloud/estimate",
            json={"operation_type": "cloud_ask", "asset_ids": [], "instruction": "best beach photos"},
            headers=headers,
        )
        assert est_resp.status_code == 200
        est = est_resp.json()
        assert est["provider"] == "anthropic"
        assert est["provider_label"] == "Anthropic Claude"
        assert est["model_id"] == "claude-sonnet-4-6"
        assert est["api_key_configured"] is True

        # Image cleanup still stays pinned to Gemini
        db: Database = app.state.db
        with db.read_conn() as conn:
            assert edits_q.get_task_cloud_provider(conn, "cloud_cleanup_nano") == "gemini"
            assert edits_q.get_task_cloud_provider(conn, "cloud_vlm_tag") == "anthropic"
            assert edits_q.resolve_text_pricing_per_m(conn, "anthropic", "claude-haiku-4-5-20251001") == (
                1.00,
                5.00,
            )
            assert edits_q.resolve_text_pricing_per_m(conn, "anthropic", "claude-sonnet-4-6") == (
                3.00,
                15.00,
            )
            assert edits_q.resolve_text_pricing_per_m(conn, "anthropic", "claude-opus-4-6") == (
                5.00,
                25.00,
            )

        # Delete Anthropic key cleanly
        del_resp = client.delete("/api/settings/secrets/anthropic-api-key", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.json() == {"configured": False, "hint": None}
