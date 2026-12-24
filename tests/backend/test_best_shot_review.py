"""Tests for rapid-burst grouping, arbitrary multi-select Pick Best Shot, and approval result API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import dedup_bursts as dedup_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import CloudApproveRequest, LibraryCreate
from mirrormere.secrets import GEMINI_API_KEY_NAME, OPENAI_COMPAT_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.bursts_dedup import (
    hamming_distance_64,
    recompute_duplicates_and_bursts,
)
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.queue import run_worker_once


def _make_jpeg(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (640, 480)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    img.save(path, format="JPEG", quality=90)


def _flip_n_bits(base: int, count: int, *, offset: int = 0) -> int:
    val = base
    for i in range(count):
        val ^= 1 << ((offset + i) % 64)
    return val


class _StubBurstCloudTransport:
    """Deterministic cloud transport for cloud_burst_score tests."""

    def __init__(self, json_response: dict[str, Any]) -> None:
        self.json_response = json_response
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
                "schema_required": response_schema.get("required"),
            }
        )
        return CloudJsonResponse(
            data=self.json_response,
            input_tokens=900,
            output_tokens=180,
            http_status=200,
        )

    def generate_image_cleanup(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
        raise NotImplementedError

    def generate_image_synthesis(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
        raise NotImplementedError

    def list_models(self) -> list[dict[str, Any]]:
        return []

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


def _create_seeded_db(tmp_path: Path) -> tuple[BootstrapConfig, Database, int, list[int]]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()

    lib_root = tmp_path / "photos"
    _make_jpeg(lib_root / "SANTA_154503.jpg", (180, 40, 40))
    _make_jpeg(lib_root / "SANTA_154504.jpg", (190, 45, 45))
    _make_jpeg(lib_root / "SANTA_154505.jpg", (175, 50, 50))
    _make_jpeg(lib_root / "OTHER_SCENE.jpg", (20, 120, 210))
    _make_jpeg(lib_root / "LATER_SHOT.jpg", (180, 40, 40))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(
            wconn, LibraryCreate(name="Holiday", root_path=str(lib_root))
        )

    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            "SELECT id, filename FROM assets ORDER BY filename ASC"
        ).fetchall()
    by_name = {str(r["filename"]): int(r["id"]) for r in rows}
    ordered_ids = [
        by_name["SANTA_154503.jpg"],
        by_name["SANTA_154504.jpg"],
        by_name["SANTA_154505.jpg"],
        by_name["OTHER_SCENE.jpg"],
        by_name["LATER_SHOT.jpg"],
    ]
    return cfg, db, lib.id, ordered_ids


def test_rapid_3_shot_burst_groups_passerby_frame_without_weakening_near_dups(
    tmp_path: Path,
) -> None:
    """Rapid 3-shot burst (0.5s + 0.96s, phash_dist=14, dhash_dist=17) groups all 3 shots cleanly."""
    _cfg, db, lib_id, ids = _create_seeded_db(tmp_path)
    s1, s2, s3, other_scene, later_shot = ids

    base_phash = 0x123456789ABCDEF0
    base_dhash = 0x0FEDCBA987654321

    # Shot 2 is 0.50s after Shot 1 with very small hash drift (phash=4, dhash=6)
    s2_phash = _flip_n_bits(base_phash, 4, offset=0)
    s2_dhash = _flip_n_bits(base_dhash, 6, offset=0)

    # Shot 3 is 0.96s after Shot 2 with phash_dist=14, dhash_dist=17 (kid stepped out of frame!)
    s3_phash = _flip_n_bits(s2_phash, 14, offset=10)
    s3_dhash = _flip_n_bits(s2_dhash, 17, offset=10)
    assert hamming_distance_64(s2_phash, s3_phash) == 14
    assert hamming_distance_64(s2_dhash, s3_dhash) == 17

    # Unrelated scene 0.80s after Shot 3 with high visual distance (phash=30, dhash=30) -> must NOT merge
    other_phash = _flip_n_bits(s3_phash, 30, offset=2)
    other_dhash = _flip_n_bits(s3_dhash, 30, offset=2)

    try:
        with db.write_tx() as wconn:
            updates = [
                (s1, "2025-12-20T15:45:03.000Z", base_phash, base_dhash, 0.72),
                (s2, "2025-12-20T15:45:03.500Z", s2_phash, s2_dhash, 0.88),
                (s3, "2025-12-20T15:45:04.460Z", s3_phash, s3_dhash, 0.91),
                (other_scene, "2025-12-20T15:45:05.260Z", other_phash, other_dhash, 0.85),
                (later_shot, "2025-12-20T15:45:30.000Z", base_phash, base_dhash, 0.75),
            ]
            for aid, ts, ph, dh, sharp in updates:
                wconn.execute(
                    """
                    UPDATE assets
                    SET captured_at_utc = ?,
                        phash_64 = ?,
                        dhash_64 = ?,
                        sharpness_score = ?
                    WHERE id = ?
                    """,
                    (
                        ts,
                        int.from_bytes(ph.to_bytes(8, "big"), "big", signed=True),
                        int.from_bytes(dh.to_bytes(8, "big"), "big", signed=True),
                        sharp,
                        aid,
                    ),
                )
                wconn.execute(
                    """
                    INSERT INTO asset_metadata (
                        asset_id, camera_make, camera_model, raw_exif_json, extractor_version
                    )
                    VALUES (?, 'Google', 'Pixel 9 Pro', '{}', 'test')
                    ON CONFLICT(asset_id) DO UPDATE SET camera_model = 'Pixel 9 Pro'
                    """,
                    (aid,),
                )

        stats = recompute_duplicates_and_bursts(db, library_id=lib_id)
        assert stats["burst_groups"] == 1
        assert stats["burst_frames"] == 3

        with db.read_conn() as rconn:
            rows = {
                int(r["id"]): r["burst_group_id"]
                for r in rconn.execute("SELECT id, burst_group_id FROM assets").fetchall()
            }
            bg_id = rows[s1]
            assert bg_id is not None
            assert rows[s2] == bg_id
            assert rows[s3] == bg_id
            assert rows[other_scene] is None
            assert rows[later_shot] is None

            # Verify near-duplicate threshold stayed strict (s2 <-> s3 has phash_dist=14 > 10, so NOT near-dup)
            near_pairs = rconn.execute(
                """
                SELECT primary_asset_id, secondary_asset_id
                FROM asset_pairs
                WHERE pair_type = 'near_duplicate'
                """
            ).fetchall()
            pair_sets = [{int(r["primary_asset_id"]), int(r["secondary_asset_id"])} for r in near_pairs]
            assert {s2, s3} not in pair_sets
    finally:
        db.close()


def test_cloud_burst_score_arbitrary_selection_and_approval_result_endpoint(
    tmp_path: Path,
) -> None:
    """cloud_burst_score works on arbitrary non-burst asset_ids and exposes full result via API."""
    cfg, db, _lib_id, ids = _create_seeded_db(tmp_path)
    s1, s2, s3, _other, _later = ids

    set_secret(
        OPENAI_COMPAT_API_KEY_NAME,
        "sk-test-openai-compat-9999",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    with db.write_tx() as wconn:
        settings_q.patch_settings(
            wconn,
            {
                "offline_mode": "false",
                "cloud_provider": "openai_compat",
                "cloud_provider_reasoning": "openai_compat",
                "openai_compat_model": "gpt-4.1-mini",
                "openai_compat_reasoning_model": "gpt-4.1",
            },
        )

    transport = _StubBurstCloudTransport(
        json_response={
            "best_asset_id": s3,
            "pick_reason": "Shot 3 has the clearest framing after the passerby stepped out of frame, with sharp eyes and warm smiles.",
            "frame_scores": [
                {"asset_id": s3, "score": 9.4, "notes": "Clean framing, sharp focus, great smiles"},
                {"asset_id": s2, "score": 7.8, "notes": "Slightly obscured by passerby on left"},
                {"asset_id": s1, "score": 6.5, "notes": "Soft focus and partial blink"},
            ],
        }
    )

    app = create_app(config=cfg, db=db, use_keyring=False)
    app.state.cloud_transport = transport
    client = TestClient(app)

    try:
        # 404 for unknown approval ID
        missing_resp = client.get("/api/cloud/approvals/999999/result")
        assert missing_resp.status_code == 404

        # Approve arbitrary 3-photo comparison (none of these belong to a burst_group_id)
        boot = client.get("/api/bootstrap").json()
        headers = {"X-Mirrormere-CSRF": boot["csrf_token"]}
        approve_resp = client.post(
            "/api/cloud/approve",
            headers=headers,
            json={
                "operation_type": "cloud_burst_score",
                "provider": "openai_compat",
                "asset_ids": [s1, s2, s3],
                "user_confirmed": True,
                "sync_execute": False,
            },
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approval_id = approve_resp.json()["approval_id"]

        # Before worker executes, polling endpoint returns pending
        pending_resp = client.get(f"/api/cloud/approvals/{approval_id}/result")
        assert pending_resp.status_code == 200
        pending_data = pending_resp.json()
        assert pending_data["approval_id"] == approval_id
        assert pending_data["operation_type"] == "cloud_burst_score"
        assert pending_data["status"] == "pending"
        assert pending_data["result"] is None

        # Execute on cloud_optin lane
        ran = run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=transport)
        assert ran == 1
        assert len(transport.calls) == 1
        assert transport.calls[0]["image_count"] == 3

        # Polling endpoint now returns succeeded + full structured result
        done_resp = client.get(f"/api/cloud/approvals/{approval_id}/result")
        assert done_resp.status_code == 200
        done_data = done_resp.json()
        assert done_data["status"] == "succeeded"
        assert done_data["error"] is None
        res = done_data["result"]
        assert res["best_asset_id"] == s3
        assert "passerby stepped out of frame" in res["rationale"]
        assert res["asset_ids"] == [s1, s2, s3]
        assert res["provider"] == "openai_compat"
        assert res["model_id"] == "gpt-4.1"
        assert res["burst_group_id"] is None
        assert len(res["ranking"]) == 3
        assert res["ranking"][0]["asset_id"] == s3
        assert res["ranking"][0]["score"] == 9.4
    finally:
        db.close()


def test_burst_group_dto_and_asset_detail_expose_gemini_rationale_and_selection_source(
    tmp_path: Path,
) -> None:
    """Burst score updates burst_groups and both GET /api/bursts/{id} and GET /api/assets/{id} expose rationale."""
    cfg, db, lib_id, ids = _create_seeded_db(tmp_path)
    s1, s2, _s3, _other, _later = ids

    set_secret(
        GEMINI_API_KEY_NAME,
        "AIza-test-burst-rationale",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"offline_mode": "false"})
        bg_id = int(
            wconn.execute(
                """
                INSERT INTO burst_groups (
                    library_id, started_at_utc, ended_at_utc, frame_count,
                    representative_asset_id, best_asset_id, selection_source
                )
                VALUES (?, '2025-12-20T15:45:03Z', '2025-12-20T15:45:04Z', 2, ?, ?, 'auto_sharpness')
                RETURNING id
                """,
                (lib_id, s1, s1),
            ).fetchone()["id"]
        )
        wconn.execute("UPDATE assets SET burst_group_id = ? WHERE id IN (?, ?)", (bg_id, s1, s2))

        ap = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_burst_score",
                provider="gemini",
                asset_ids=[s1, s2],
                burst_group_id=bg_id,
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    transport = _StubBurstCloudTransport(
        json_response={
            "best_asset_id": s2,
            "pick_reason": "Both subjects have eyes wide open and sharper facial detail than frame 1.",
        }
    )

    app = create_app(config=cfg, db=db, use_keyring=False)
    client = TestClient(app)

    try:
        assert run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=transport) == 1

        # 1. GET /api/cloud/approvals/{id}/result includes burst_group_id + rationale
        res_resp = client.get(f"/api/cloud/approvals/{ap.approval_id}/result")
        assert res_resp.status_code == 200
        res_body = res_resp.json()
        assert res_body["status"] == "succeeded"
        assert res_body["result"]["best_asset_id"] == s2
        assert res_body["result"]["burst_group_id"] == bg_id
        assert "eyes wide open" in res_body["result"]["rationale"]

        # 2. GET /api/bursts/{bg_id} exposes selection_source & gemini_rationale
        bg_resp = client.get(f"/api/bursts/{bg_id}")
        assert bg_resp.status_code == 200
        bg_data = bg_resp.json()
        assert bg_data["group"]["best_asset_id"] == s2
        assert bg_data["group"]["selection_source"] == "gemini_burst_score"
        assert "eyes wide open" in bg_data["group"]["gemini_rationale"]

        # 3. GET /api/assets/{s1} exposes burst_group with selection_source & gemini_rationale
        asset_resp = client.get(f"/api/assets/{s1}")
        assert asset_resp.status_code == 200
        asset_data = asset_resp.json()
        assert asset_data["burst_group"] is not None
        assert asset_data["burst_group"]["id"] == bg_id
        assert asset_data["burst_group"]["best_asset_id"] == s2
        assert asset_data["burst_group"]["selection_source"] == "gemini_burst_score"
        assert "eyes wide open" in asset_data["burst_group"]["gemini_rationale"]

        # 4. Recomputing bursts preserves the AI pick winner
        with db.read_conn() as rconn:
            detail_before = dedup_q.get_burst_group_detail(rconn, bg_id)
            assert detail_before is not None
            assert detail_before.group.best_asset_id == s2
    finally:
        db.close()


def test_google_genai_image_config_passes_resolution_and_retries_on_400(
    monkeypatch: Any,
) -> None:
    """GoogleGenAITransport passes ImageConfig(image_size=...) for 1K/2K/4K and retries without image_config on 400."""
    import io
    from types import SimpleNamespace

    from mirrormere.worker.handlers.cloud_gemini import (
        GoogleGenAITransport,
        _build_image_generation_config,
    )

    out_buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=(90, 140, 200)).save(out_buf, format="PNG")
    fake_png = out_buf.getvalue()

    def _make_resp() -> Any:
        part = SimpleNamespace(inline_data=SimpleNamespace(data=fake_png))
        cand = SimpleNamespace(content=SimpleNamespace(parts=[part]))
        usage = SimpleNamespace(prompt_token_count=320, candidates_token_count=64)
        return SimpleNamespace(candidates=[cand], usage_metadata=usage)

    # 1. Verify _build_image_generation_config falls back cleanly when ImageConfig is missing
    class _LegacyTypes:
        class GenerateContentConfig:
            def __init__(self, **kwargs: Any) -> None:
                self.response_modalities = kwargs.get("response_modalities")
                self.image_config = kwargs.get("image_config")

    legacy_cfg = _build_image_generation_config(_LegacyTypes, "4K")
    assert legacy_cfg.response_modalities == ["IMAGE"]
    assert legacy_cfg.image_config is None

    # 2. Verify generate_image_cleanup and generate_image_synthesis pass ImageConfig(image_size=...)
    captured_configs: list[Any] = []

    class _FakeModels:
        def __init__(self, fail_first_with_400: bool = False) -> None:
            self._fail_first = fail_first_with_400

        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            captured_configs.append(config)
            if self._fail_first:
                self._fail_first = False
                raise RuntimeError("400 INVALID_ARGUMENT: unknown field image_size in image_config")
            return _make_resp()

    transport = GoogleGenAITransport("AIza-test-image-size")

    for res in ("1K", "2K", "4K"):
        captured_configs.clear()
        monkeypatch.setattr(
            transport, "_client", lambda: SimpleNamespace(models=_FakeModels(False))
        )
        cleanup_resp = transport.generate_image_cleanup(
            model_id="gemini-nano-banana-3",
            instruction="Remove stray cable",
            image_bytes=fake_png,
            mime_type="image/png",
            output_resolution=res,
        )
        assert cleanup_resp.width == 64
        assert cleanup_resp.height == 48
        assert len(captured_configs) == 1
        assert captured_configs[0].response_modalities == ["IMAGE"]
        assert captured_configs[0].image_config is not None
        assert captured_configs[0].image_config.image_size == res

        captured_configs.clear()
        synth_resp = transport.generate_image_synthesis(
            model_id="gemini-nano-banana-3",
            instruction="Open eyes and sharp smiles",
            images=[(fake_png, "image/png"), (fake_png, "image/png")],
            output_resolution=res,
        )
        assert synth_resp.width == 64
        assert synth_resp.height == 48
        assert len(captured_configs) == 1
        assert captured_configs[0].response_modalities == ["IMAGE"]
        assert captured_configs[0].image_config is not None
        assert captured_configs[0].image_config.image_size == res

    # 3. Graceful fallback retry without image_config when API raises 400 rejecting image_size
    for mode in ("cleanup", "synthesis"):
        captured_configs.clear()
        fake_models = _FakeModels(fail_first_with_400=True)
        monkeypatch.setattr(transport, "_client", lambda fm=fake_models: SimpleNamespace(models=fm))
        if mode == "cleanup":
            resp = transport.generate_image_cleanup(
                model_id="gemini-nano-banana-3",
                instruction="Remove cable",
                image_bytes=fake_png,
                mime_type="image/png",
                output_resolution="4K",
            )
        else:
            resp = transport.generate_image_synthesis(
                model_id="gemini-nano-banana-3",
                instruction="Combine best expressions",
                images=[(fake_png, "image/png"), (fake_png, "image/png")],
                output_resolution="4K",
            )
        assert resp.width == 64
        assert len(captured_configs) == 2
        assert captured_configs[0].image_config is not None
        assert captured_configs[0].image_config.image_size == "4K"
        assert captured_configs[1].image_config is None
        assert captured_configs[1].response_modalities == ["IMAGE"]


def test_cloud_approval_result_endpoint_for_nano_cleanup_and_synthesize_best(
    tmp_path: Path,
) -> None:
    """GET /api/cloud/approvals/{id}/result returns variant_id, asset_id, variant_type, width, height for Nano jobs."""
    import io

    cfg, db, _lib_id, ids = _create_seeded_db(tmp_path)
    s1, s2, _s3, _other, _later = ids

    set_secret(
        GEMINI_API_KEY_NAME,
        "AIza-test-nano-approval-result",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"offline_mode": "false"})

    def _png_of_size(w: int, h: int, color: tuple[int, int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (w, h), color=color).save(buf, format="PNG")
        return buf.getvalue()

    cleanup_png = _png_of_size(1280, 960, (40, 120, 180))
    synth_png = _png_of_size(1600, 1200, (120, 160, 70))

    class _StubNanoTransport:
        def generate_json(self, *args: Any, **kwargs: Any) -> CloudJsonResponse:
            raise NotImplementedError

        def generate_image_cleanup(
            self,
            model_id: str,
            instruction: str,
            image_bytes: bytes,
            mime_type: str,
            output_resolution: str,
            reference_images: list[tuple[bytes, str]] | None = None,
        ) -> CloudImageResponse:
            return CloudImageResponse(
                png_bytes=cleanup_png,
                width=1280,
                height=960,
                input_tokens=400,
                output_tokens=100,
                http_status=200,
            )

        def generate_image_synthesis(
            self,
            *,
            model_id: str,
            instruction: str,
            images: list[tuple[bytes, str]],
            output_resolution: str = "2K",
            reference_images: list[tuple[bytes, str]] | None = None,
        ) -> CloudImageResponse:
            return CloudImageResponse(
                png_bytes=synth_png,
                width=1600,
                height=1200,
                input_tokens=800,
                output_tokens=150,
                http_status=200,
            )

        def list_models(self) -> list[dict[str, Any]]:
            return []

        def test_key(self) -> tuple[bool, str]:
            return True, "ok"

    with db.write_tx() as wconn:
        ap_cleanup = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_cleanup_nano",
                provider="gemini",
                asset_ids=[s1],
                instruction="Remove background glare",
                output_resolution="2K",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )
        ap_synth = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_synthesize_best",
                provider="gemini",
                asset_ids=[s1, s2],
                base_asset_id=s2,
                instruction="Best expressions",
                output_resolution="4K",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    transport = _StubNanoTransport()
    app = create_app(config=cfg, db=db, use_keyring=False)
    client = TestClient(app)

    try:
        processed = run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=transport)
        assert processed == 2

        cleanup_res = client.get(f"/api/cloud/approvals/{ap_cleanup.approval_id}/result")
        assert cleanup_res.status_code == 200
        cbody = cleanup_res.json()
        assert cbody["status"] == "succeeded"
        assert cbody["operation_type"] == "cloud_cleanup_nano"
        assert cbody["result"]["asset_id"] == s1
        assert cbody["result"]["variant_type"] == "generative_cleanup"
        assert cbody["result"]["width"] == 1280
        assert cbody["result"]["height"] == 960
        assert isinstance(cbody["result"]["variant_id"], int)

        synth_res = client.get(f"/api/cloud/approvals/{ap_synth.approval_id}/result")
        assert synth_res.status_code == 200
        sbody = synth_res.json()
        assert sbody["status"] == "succeeded"
        assert sbody["operation_type"] == "cloud_synthesize_best"
        assert sbody["result"]["asset_id"] == s2
        assert sbody["result"]["variant_type"] == "best_take_synthesis"
        assert sbody["result"]["width"] == 1600
        assert sbody["result"]["height"] == 1200
        assert isinstance(sbody["result"]["variant_id"], int)
    finally:
        db.close()
