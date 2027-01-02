"""Regression tests for Sony A7CR RAW color neutrality, portrait preview orientation, XMP TZ ordering, and GPU worker VRAM/heartbeat resilience."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from PIL import Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.imaging import linear_pipeline as lp
from mirrormere.imaging import raw_denoise as rd
from mirrormere.worker import gpu_client
from mirrormere.worker.handlers import metadata as meta_h
from mirrormere.worker.handlers import proxies as proxies_h


def _sony_a7cr_packed_bayer() -> rd.PackedBayer:
    """Real Sony ILCE-7CR `rgb_xyz_matrix` and WB gains captured from DSC02416.ARW."""
    rgb_xyz = np.array(
        [
            [0.7375, -0.2564, -0.0448],
            [-0.4342, 1.2446, 0.2116],
            [-0.0870, 0.1610, 0.6742],
        ],
        dtype=np.float32,
    )
    return rd.PackedBayer(
        tensor=np.zeros((1, 4, 8, 8), dtype=np.float32),
        orig_h=16,
        orig_w=16,
        pad_top=0,
        pad_bottom=0,
        pad_left=0,
        pad_right=0,
        raw_pattern=np.array([[0, 1], [3, 2]], dtype=np.int32),
        wb_gains=np.array([1784.0 / 1024.0, 1.0, 2546.0 / 1024.0], dtype=np.float32),
        rgb_xyz_matrix=rgb_xyz,
        clipped_mask=np.zeros((16, 16), dtype=bool),
        flip=0,
    )


def test_camera_rgb_to_linear_srgb_preserves_neutral_white_and_green_channel() -> None:
    packed = _sony_a7cr_packed_bayer()

    # 1. Pre-WB neutral gray sensor reading ([0.5/wb_R, 0.5/wb_G, 0.5/wb_B]) must map to exact [0.5, 0.5, 0.5]
    neutral_cam = np.broadcast_to(
        (np.float32(0.5) / packed.wb_gains)[None, None, :],
        (8, 8, 3),
    ).copy()
    neutral_srgb = rd._camera_rgb_to_linear_srgb(neutral_cam, packed)
    assert np.allclose(neutral_srgb, 0.5, atol=1e-4), (
        f"Expected neutral [0.5, 0.5, 0.5], got {neutral_srgb[0, 0]}"
    )

    # 2. Real Sony DSC02416.ARW white-shirt highlight where Green clipped at 1.0 before R (0.83) and B (0.63):
    #    must map to pure neutral white [1.0, 1.0, 1.0], NEVER magenta!
    shirt_highlight_cam = np.full((8, 8, 3), [0.8257, 1.0, 0.6274], dtype=np.float32)
    shirt_srgb = rd._camera_rgb_to_linear_srgb(shirt_highlight_cam, packed)
    assert np.allclose(shirt_srgb, 1.0, atol=1e-3), (
        f"Expected neutral white [1.0, 1.0, 1.0] (no pink cast), got {shirt_srgb[0, 0]}"
    )

    # 3. Pure green pre-WB input stays strongly green (not crushed below red/blue)
    green_cam = (np.array([[[0.2, 0.8, 0.2]]], dtype=np.float32) / packed.wb_gains[None, None, :])
    green_srgb = rd._camera_rgb_to_linear_srgb(green_cam, packed)
    r, g, b = float(green_srgb[0, 0, 0]), float(green_srgb[0, 0, 1]), float(green_srgb[0, 0, 2])
    assert g > 1.0 and g > r * 3.0 and g > b * 3.0


def test_decode_raw_linear_f32_uses_clip_highlight_mode_not_blend(tmp_path: Path) -> None:
    import rawpy  # type: ignore[import-not-found]

    recorded_kwargs: dict[str, Any] = {}

    class _FakeRaw:
        def __enter__(self) -> _FakeRaw:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def postprocess(self, **kwargs: Any) -> np.ndarray:
            recorded_kwargs.update(kwargs)
            return np.full((16, 24, 3), 32768, dtype=np.uint16)

    fake_file = tmp_path / "DSC02416.ARW"
    fake_file.write_bytes(b"fake-raw")

    with patch.object(rawpy, "imread", return_value=_FakeRaw()):
        out = lp.decode_raw_linear_f32(fake_file)

    assert out.shape == (16, 24, 3)
    assert recorded_kwargs["highlight_mode"] == rawpy.HighlightMode.Clip
    assert recorded_kwargs["no_auto_bright"] is False
    assert recorded_kwargs["bright"] == pytest.approx(0.45)
    assert "exp_shift" not in recorded_kwargs


def test_match_midtone_gain_aligns_high_gain_auto_bright_raw_without_clamping() -> None:
    """Bayer ONNX output at raw sensor scale must align cleanly to 3.5x auto-bright linear reference."""
    rng = np.random.default_rng(7)
    sensor_lin = rng.uniform(0.03, 0.22, size=(64, 64, 3)).astype(np.float32)
    ref_auto_bright = sensor_lin * np.float32(3.5)

    aligned, gain = rd.match_midtone_gain(sensor_lin, ref_auto_bright)
    assert gain == pytest.approx(3.5, rel=0.02)
    assert float(np.median(aligned)) == pytest.approx(float(np.median(ref_auto_bright)), rel=0.03)


def test_media_proxy_base_param_never_double_crops_edited_asset(tmp_path: Path) -> None:
    """GET /media/proxy/{id}/loupe_2560?base=1 must stay uncropped after edit_proxy_gen bakes a crop."""
    from fastapi.testclient import TestClient

    from mirrormere.api.app import create_app
    from mirrormere.config import BootstrapConfig
    from mirrormere.db.connection import Database
    from mirrormere.db.queries import edits_cloud as edits_q
    from mirrormere.db.queries import libraries as libs_q
    from mirrormere.models import LibraryCreate, ParametricRecipe
    from mirrormere.worker.handlers import proxies as proxies_h

    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()
    src = lib_dir / "wide.jpg"
    Image.new("RGB", (900, 600), (140, 110, 160)).save(src, "JPEG")

    cfg = BootstrapConfig(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Main", root_path=str(lib_dir)))
        cur = wconn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, ext, stem, media_type, mime_type,
                file_size, mtime_ns, width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (
                ?, 'wide.jpg', '', 'wide.jpg', '.jpg', 'wide', 'photo', 'image/jpeg',
                ?, ?, 900, 600, 1.5, '2026-12-12T18:00:00.000Z', 2026, 12, 12
            )
            """,
            (int(lib.id), src.stat().st_size, src.stat().st_mtime_ns),
        )
        aid = int(cur.lastrowid)
        edits_q.save_edit_stack(
            wconn,
            aid,
            ParametricRecipe(crop_x=0.25, crop_y=0.0, crop_w=0.45, crop_h=1.0),
        )

    proxies_h.render_edited_proxies_for_asset(db, cfg, aid)

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="test-csrf",
        allow_test_hosts=True,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    client = TestClient(app)

    # Regular loupe_2560 has the portrait crop baked in (for Android / non-WebGL viewers)
    r_edited = client.get(f"/media/proxy/{aid}/loupe_2560")
    assert r_edited.status_code == 200
    with Image.open(io.BytesIO(r_edited.content)) as im_ed:
        assert im_ed.width < im_ed.height

    # `?base=1` MUST return the full uncropped 3:2 landscape base image (for WebGL Darkroom + Crop!)
    r_base = client.get(f"/media/proxy/{aid}/loupe_2560?base=1")
    assert r_base.status_code == 200
    with Image.open(io.BytesIO(r_base.content)) as im_base:
        assert im_base.width > im_base.height
        assert (im_base.width / im_base.height) == pytest.approx(1.5, abs=0.05)

    db.close()


def test_vram_aware_tile_adaptation_and_cuda_oom_retry_ladder(tmp_path: Path) -> None:
    assert rd._adapt_tile_for_free_vram(512, 6000) == 512
    assert rd._adapt_tile_for_free_vram(512, 1800) == 256
    assert rd._adapt_tile_for_free_vram(512, 1000) == 192
    assert rd._adapt_tile_for_free_vram(512, 500) == 128
    assert rd._adapt_tile_for_free_vram(256, 6000) == 256

    assert rd._is_cuda_oom_error(
        RuntimeError("BFCArena::AllocateRawInternal Failed to allocate memory for requested buffer")
    )
    assert rd._is_cuda_oom_error(RuntimeError("CUDNN_STATUS_ALLOC_FAILED"))
    assert not rd._is_cuda_oom_error(ValueError("invalid shape"))

    # Simulate a fake ONNX model file whose CUDA sessions fail with OOM until falling back to CPU
    fake_onnx = tmp_path / "fake.onnx"
    fake_onnx.write_bytes(b"fake-onnx")
    spec = rd.DenoiseModelSpec(
        model_id="test_bayer",
        name="Test Bayer",
        cfa_type="bayer",
        input_layout="rggb_4ch",
        scale=2,
        tile_size=256,
        overlap=16,
        onnx_path=fake_onnx,
        is_builtin=False,
    )

    attempted_devices: list[str] = []

    class _FakeInput:
        name = "input"
        shape = [1, 4, None, None]
        type = "tensor(float)"

    class _FakeOutput:
        name = "output"

    class _FakeSession:
        def __init__(self, _path: str, sess_options: Any = None, providers: Any = None) -> None:
            prov_name = providers[0][0] if isinstance(providers[0], tuple) else providers[0]
            self._prov = prov_name
            attempted_devices.append(prov_name)
            if prov_name == "CUDAExecutionProvider":
                raise RuntimeError("cudaErrorMemoryAllocation: out of memory")

        def get_providers(self) -> list[str]:
            return [self._prov]

        def get_inputs(self) -> list[Any]:
            return [_FakeInput()]

        def get_outputs(self) -> list[Any]:
            return [_FakeOutput()]

        def run(self, _outs: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            inp = feed["input"]
            _, _, h, w = inp.shape
            return [np.full((1, 3, h * 2, w * 2), 0.25, dtype=np.float32)]

    import onnxruntime as ort  # type: ignore[import-not-found]

    inp = np.full((1, 4, 32, 32), 0.25, dtype=np.float32)
    with (
        patch.object(rd, "_detect_free_cuda_vram_mb", return_value=1500),
        patch.object(
            rd,
            "_select_onnx_providers",
            side_effect=lambda dev, free_vram_mb=None: (
                ([("CUDAExecutionProvider", {})], "cuda")
                if dev != "cpu"
                else (["CPUExecutionProvider"], "cpu")
            ),
        ),
        patch.object(ort, "InferenceSession", _FakeSession),
    ):
        out, provider = rd.run_tiled_onnx_denoise(inp, spec, device="cuda")

    assert provider == "cpu"
    assert out.shape == (64, 64, 3)
    assert "CUDAExecutionProvider" in attempted_devices
    assert attempted_devices[-1] == "CPUExecutionProvider"


def test_portrait_raw_landscape_embedded_preview_is_rotated_upright(tmp_path: Path) -> None:
    # Create an unrotated landscape JPEG (640x428, no EXIF orientation tag) like Sony's -PreviewImage
    buf = io.BytesIO()
    Image.new("RGB", (640, 428), color=(180, 90, 140)).save(buf, format="JPEG", quality=90)
    preview_bytes = buf.getvalue()

    fake_arw = tmp_path / "DSC02408.ARW"
    fake_arw.write_bytes(b"fake-arw")

    with (
        patch.object(proxies_h, "_extract_embedded_raw_preview", return_value=preview_bytes),
        patch.object(proxies_h, "_read_raw_exif_orientation", return_value=8),
    ):
        vips_img = proxies_h._decode_to_vips_thumbnail(
            fake_arw,
            max_edge=640,
            media_type="photo",
            is_raw=True,
            tier="grid_640",
            duration_ms=None,
        )

    # Orientation 8 rotates 640x428 landscape preview 270 deg CW -> 428x640 portrait!
    assert vips_img.width == 428
    assert vips_img.height == 640


def test_xmp_naive_timestamp_inherits_exif_tz_and_does_not_clobber_camera_time() -> None:
    # 1. Direct helper test: naive XMP timestamp inherits EXIF OffsetTimeOriginal
    parsed_direct = meta_h._parse_xmp_datetime("2026-12-12T19:39:21", offset_raw="-05:00")
    assert parsed_direct is not None
    utc_dt, tz_min, precision = parsed_direct
    assert tz_min == -300
    assert precision == "time"
    assert utc_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z") == "2026-12-13T00:39:21.000Z"

    # 2. XMP sidecar echoing the camera's own naive timestamp preserves EXIF date_source, TZ, and subseconds
    exif_raw = {
        "ExifIFD:DateTimeOriginal": "2026:12:12 19:39:21",
        "ExifIFD:SubSecTimeOriginal": "420",
        "ExifIFD:OffsetTimeOriginal": "-05:00",
        "IFD0:Make": "SONY",
        "IFD0:Model": "ILCE-7CR",
    }
    xmp_echo = {
        "date_created": "2026-12-12T19:39:21",
        "rating": 5,
    }
    parsed = meta_h.parse_normalized_metadata(
        exif_raw,
        filename="DSC02457.ARW",
        mtime_ns=1_798_000_000_000_000_000,
        sidecar_xmp=xmp_echo,
    )
    assert parsed["date_source"] == "exif_original"
    assert parsed["captured_tz_offset_min"] == -300
    assert parsed["captured_at_utc"] == "2026-12-13T00:39:21.420Z"

    # 3. Genuine XMP user date override (different day/time) still wins AND inherits EXIF TZ if naive
    xmp_edited = {
        "date_created": "2026-12-14T10:00:00",
    }
    parsed_edited = meta_h.parse_normalized_metadata(
        exif_raw,
        filename="DSC02457.ARW",
        mtime_ns=1_798_000_000_000_000_000,
        sidecar_xmp=xmp_edited,
    )
    assert parsed_edited["date_source"] == "xmp"
    assert parsed_edited["captured_tz_offset_min"] == -300
    assert parsed_edited["captured_at_utc"] == "2026-12-14T15:00:00.000Z"


def test_active_remote_gpu_worker_prevents_cpu_theft_and_yields_vlm_local(tmp_path: Path) -> None:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()

    now_ms = jobs_q.current_time_ms()
    old_created_at = "2026-01-01T00:00:00.000Z"  # much older than GPU_WORKER_YIELD_MAX_WAIT_SEC

    with db.write_tx() as wconn:
        j1, _ = jobs_q.enqueue_job(
            wconn,
            lane="thumbs",
            job_type="batch_export_asset",
            dedupe_key="exp:1",
            payload={"batch_id": "b1", "compute_preference": "auto"},
        )
        j2, _ = jobs_q.enqueue_job(
            wconn,
            lane="thumbs",
            job_type="batch_export_asset",
            dedupe_key="exp:2",
            payload={"batch_id": "b1", "compute_preference": "auto"},
        )
        j_cpu, _ = jobs_q.enqueue_job(
            wconn,
            lane="thumbs",
            job_type="batch_export_asset",
            dedupe_key="exp:cpu",
            payload={"batch_id": "b1", "compute_preference": "homelab_cpu"},
        )
        # Backdate all jobs well past GPU_WORKER_YIELD_MAX_WAIT_SEC
        wconn.execute("UPDATE jobs SET created_at = ?", (old_created_at,))

        # ProArt claims j1 and reports active_job_id=j1 in heartbeat
        claimed = jobs_q.claim_gpu_job(wconn, worker_id="gpu:ProartP16", now_ms=now_ms)
        assert claimed is not None and int(claimed["id"]) == j1
        jobs_q.record_gpu_worker_heartbeat(
            wconn,
            worker_id="gpu:ProartP16",
            hostname="ProartP16",
            cuda_available=True,
            active_job_id=j1,
            now_ms=now_ms,
        )

        # VLM local must yield while ProArt is actively working a batch
        assert jobs_q.has_active_remote_gpu_workload(wconn, now_ms=now_ms) is True

        # Homelab CPU claims ONLY the explicit homelab_cpu job, NEVER steals j2!
        first_homelab = jobs_q.claim_job(
            wconn,
            lane="thumbs",
            worker_id="homelab-cpu",
            now_ms=now_ms,
            yield_gpu_jobs=True,
        )
        assert first_homelab is not None and int(first_homelab["id"]) == j_cpu

        second_homelab = jobs_q.claim_job(
            wconn,
            lane="thumbs",
            worker_id="homelab-cpu",
            now_ms=now_ms,
            yield_gpu_jobs=True,
        )
        assert second_homelab is None, "Homelab must not steal j2 while ProArt is active on j1"

        # Finish j1 & j2 and clear active_job_id -> VLM local can resume!
        jobs_q.complete_job(wconn, job_id=j1, worker_id="gpu:ProartP16")
        claimed2 = jobs_q.claim_gpu_job(wconn, worker_id="gpu:ProartP16", now_ms=now_ms)
        assert claimed2 is not None and int(claimed2["id"]) == j2
        jobs_q.complete_job(wconn, job_id=j2, worker_id="gpu:ProartP16")
        jobs_q.record_gpu_worker_heartbeat(
            wconn,
            worker_id="gpu:ProartP16",
            hostname="ProartP16",
            cuda_available=True,
            active_job_id=None,
            now_ms=now_ms,
        )
        assert jobs_q.has_active_remote_gpu_workload(wconn, now_ms=now_ms) is False


def test_release_local_llama_vram_unloads_when_vram_tight(monkeypatch: pytest.MonkeyPatch) -> None:
    unloaded_models: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/models" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "qwen/qwen3.5-4b", "status": {"value": "unloaded"}},
                        {"id": "qwen/qwen4-35b-a3b", "status": {"value": "loaded"}},
                    ]
                },
            )
        if request.url.path == "/models/unload" and request.method == "POST":
            import json

            body = json.loads(request.content.decode("utf-8"))
            unloaded_models.append(body["model"])
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    orig_client = gpu_client.httpx.Client

    def _patched_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(gpu_client.httpx, "Client", _patched_client)
    monkeypatch.setattr(gpu_client.time, "sleep", lambda _s: None)

    # Plenty of VRAM -> no-op
    with patch.object(gpu_client, "_query_local_free_vram_mb", return_value=6400):
        assert gpu_client.release_local_llama_vram(min_free_mb=2500) == []
        assert unloaded_models == []

    # Tight VRAM -> unloads loaded llama-server model
    with patch.object(gpu_client, "_query_local_free_vram_mb", side_effect=[180, 7300]):
        res = gpu_client.release_local_llama_vram(min_free_mb=2500)
        assert res == ["qwen/qwen4-35b-a3b"]
        assert unloaded_models == ["qwen/qwen4-35b-a3b"]


def test_warm_cuda_session_cache_reuses_session_and_evicts_cleanly(tmp_path: Path) -> None:
    fake_onnx = tmp_path / "warm_model.onnx"
    fake_onnx.write_bytes(b"fake-onnx")
    spec = rd.DenoiseModelSpec(
        model_id="warm_test",
        name="Warm Test",
        cfa_type="bayer",
        input_layout="rggb_4ch",
        scale=2,
        tile_size=128,
        overlap=16,
        onnx_path=fake_onnx,
        is_builtin=False,
    )

    init_count = [0]

    class _FakeInput:
        name = "input"
        shape = [1, 4, None, None]
        type = "tensor(float)"

    class _FakeOutput:
        name = "output"

    class _FakeCudaSession:
        def __init__(self, _path: str, sess_options: Any = None, providers: Any = None) -> None:
            init_count[0] += 1

        def get_providers(self) -> list[str]:
            return ["CUDAExecutionProvider"]

        def get_inputs(self) -> list[Any]:
            return [_FakeInput()]

        def get_outputs(self) -> list[Any]:
            return [_FakeOutput()]

        def run(self, _outs: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
            inp = feed["input"]
            _, _, h, w = inp.shape
            return [np.full((1, 3, h * 2, w * 2), 0.3, dtype=np.float32)]

    import onnxruntime as ort  # type: ignore[import-not-found]

    inp = np.full((1, 4, 32, 32), 0.3, dtype=np.float32)
    rd.set_cuda_session_caching(True)
    try:
        with (
            patch.object(rd, "_detect_free_cuda_vram_mb", return_value=6000),
            patch.object(
                rd,
                "_select_onnx_providers",
                return_value=([("CUDAExecutionProvider", {})], "cuda"),
            ),
            patch.object(ort, "InferenceSession", _FakeCudaSession),
        ):
            _, prov1 = rd.run_tiled_onnx_denoise(inp, spec, device="cuda")
            _, prov2 = rd.run_tiled_onnx_denoise(inp, spec, device="cuda")
            assert prov1 == "cuda" and prov2 == "cuda"
            assert init_count[0] == 1, "Warm CUDA cache must reuse session across consecutive jobs"

            cleared = rd.clear_onnx_session_cache()
            assert cleared == 1

            _, prov3 = rd.run_tiled_onnx_denoise(inp, spec, device="cuda")
            assert prov3 == "cuda"
            assert init_count[0] == 2
    finally:
        rd.set_cuda_session_caching(False)


def test_fast_large_image_post_processing_preserves_radiometric_accuracy() -> None:
    # 1500x1500 = 2.25M pixels (> 2M threshold) exercises the strided/downsampled fast paths
    h, w = 1500, 1500
    ref = np.full((h, w, 3), 0.4, dtype=np.float32)
    ref[600:700, 600:700, :] = 1.0  # clipped white patch
    den = np.full((h, w, 3), 0.2, dtype=np.float32)  # exact 0.5x scale
    den[600:700, 600:700, :] = 0.5

    aligned, gain = rd.match_midtone_gain(den, ref)
    assert gain == pytest.approx(2.0, abs=1e-3)
    assert float(aligned[100, 100, 1]) == pytest.approx(0.4, abs=1e-3)

    # Introduce artificial color error inside the clipped patch and verify protect_clipped_highlights repairs it
    aligned_err = aligned.copy()
    aligned_err[600:700, 600:700, 1] = 0.4
    protected = rd.protect_clipped_highlights(aligned_err, ref, radius=8)
    assert float(protected[650, 650, 1]) == pytest.approx(1.0, abs=1e-2)
    # Far outside clipped patch stays untouched
    assert float(protected[100, 100, 1]) == pytest.approx(0.4, abs=1e-3)

    # Memory-frugal blend_denoised_luminance
    blended = rd.blend_denoised_luminance(protected, ref, 75.0)
    assert blended.shape == ref.shape
    assert float(blended[100, 100, 1]) == pytest.approx(0.4, abs=1e-3)


def test_multislot_gpu_worker_heartbeats_all_active_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_GPU_CONCURRENCY", "4")
    assert gpu_client.default_gpu_worker_concurrency(cuda_available=True) == 4
    monkeypatch.delenv("MIRRORMERE_GPU_CONCURRENCY", raising=False)
    assert gpu_client.default_gpu_worker_concurrency(cuda_available=False) == 1

    seen_job_hbs: list[int] = []
    seen_worker_active: list[int | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/gpu-worker/heartbeat":
            import json

            body = json.loads(request.content.decode("utf-8"))
            seen_worker_active.append(body.get("active_job_id"))
            return httpx.Response(200, json={"online": True})
        if request.url.path.startswith("/api/gpu-worker/jobs/") and request.url.path.endswith("/heartbeat"):
            jid = int(request.url.path.split("/")[-2])
            seen_job_hbs.append(jid)
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    client = httpx.Client(base_url="http://testserver", transport=httpx.MockTransport(_handler))
    try:
        worker = gpu_client.RemoteGpuWorker(
            server_url="http://testserver",
            bearer_token="tok",
            config=cfg,
            concurrency=4,
            http_client=client,
        )
        worker._mark_job_active(101)
        worker._mark_job_active(102)
        worker.send_heartbeat(refresh_caps=False)
        assert seen_worker_active[-1] == 101
        assert sorted(seen_job_hbs) == [101, 102]

        worker._mark_job_done(101)
        seen_job_hbs.clear()
        worker.send_heartbeat(refresh_caps=False)
        assert seen_worker_active[-1] == 102
        assert seen_job_hbs == [102]
    finally:
        client.close()


def test_backlit_center_subject_triggers_smart_lighting_during_import_without_faces() -> None:
    from mirrormere.worker.handlers.auto_advisor import PhotoLight

    # Synthetic backlit stage portrait (like DSC02401.ARW on SD card import before InsightFace runs):
    # bright lavender/white outer backdrop (~0.62) with darker foreground center subjects (~0.24)
    img = np.full((128, 192, 3), 160, dtype=np.uint8)
    img[22:96, 44:148, :] = 62
    img[36:72, 68:124, :] = 34

    pl = PhotoLight.from_rgb_u8(img, face_boxes=None)
    assert pl.face_luma is None
    assert pl._is_backlit_center_subject() is True
    adj = pl.smart_adjustments()
    assert adj["smart_lighting"] >= 20.0, f"Expected Smart Lighting >= 20 on backlit subject, got {adj}"
    assert adj["shadows"] >= 12.0, f"Expected Shadows >= 12 on backlit subject, got {adj}"

    # Verify raw proxy orientation mismatch detector only flags unedited sideways RAWs
    assert proxies_h._raw_proxy_orientation_mismatched(
        is_raw=True, edit_proxy_rev=0, asset_w=6336, asset_h=9504, proxy_w=640, proxy_h=428
    ) is True
    assert proxies_h._raw_proxy_orientation_mismatched(
        is_raw=True, edit_proxy_rev=0, asset_w=6336, asset_h=9504, proxy_w=427, proxy_h=640
    ) is False
    assert proxies_h._raw_proxy_orientation_mismatched(
        is_raw=True, edit_proxy_rev=1, asset_w=6336, asset_h=9504, proxy_w=640, proxy_h=428
    ) is False


def test_auto_enhance_resolves_blown_highlights_and_harsh_face_shadows_together() -> None:
    from mirrormere.worker.handlers.auto_advisor import suggest_recipe_from_rgb

    # Simulate a group portrait with BOTH blown-out stage spotlights/highlights (top-right = 254)
    # AND one nicely lit face (left) paired with one deeply shadowed / split-lit face (right)
    img = np.full((128, 192, 3), 120, dtype=np.uint8)
    img[0:24, 140:192, :] = 254  # blown-out spotlight/window highlights (~4% of frame)
    # Face 1 (left): well-lit (~150)
    img[30:70, 35:75, :] = 150
    # Face 2 (right): harsh split lighting (left half 125, right half/eyes crushed to 20)
    img[24:64, 100:120, :] = 125
    img[24:64, 120:144, :] = 20

    face_boxes = [
        (35 / 192, 30 / 128, 75 / 192, 70 / 128),
        (100 / 192, 24 / 128, 144 / 192, 64 / 128),
    ]
    recipe, reason, _luts, metrics = suggest_recipe_from_rgb(
        img,
        face_boxes=face_boxes,
        include_film_look=False,
    )
    assert metrics["blown_highlights"] >= 0.02
    assert metrics["face_shadow_p15"] < 0.14
    assert recipe.highlights <= -18.0, f"Expected highlight recovery <= -18, got {recipe.highlights}"
    assert recipe.smart_lighting >= 28.0, f"Expected Smart Lighting >= 28, got {recipe.smart_lighting}"
    assert recipe.shadows >= 20.0, f"Expected Shadows >= 20, got {recipe.shadows}"
    assert recipe.exposure_ev <= 0.15, f"Exposure must stay highlight-safe, got {recipe.exposure_ev}"
    assert "face shadows" in reason.lower() and "highlights" in reason.lower()


def test_geo_tagger_xmp_sidecar_preserves_western_and_southern_hemispheres(tmp_path: Path) -> None:
    import shutil

    from mirrormere.worker.handlers.geo_tagger import write_gps_exif, write_gps_exif_batch

    if not shutil.which("exiftool"):
        pytest.skip("exiftool not installed")

    # 1. Existing companion .xmp sidecar (including repairing previously East-flipped tag)
    arw_path = tmp_path / "DSC02414.ARW"
    arw_path.write_bytes(b"fake-raw")
    xmp_path = tmp_path / "DSC02414.xmp"
    xmp_path.write_text(
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:exif="http://ns.adobe.com/exif/1.0/">'
        "<exif:GPSLatitude>40,26.76654N</exif:GPSLatitude>"
        "<exif:GPSLongitude>80,0.73734E</exif:GPSLongitude>"
        "</rdf:Description>"
        "</rdf:RDF></x:xmpmeta><?xpacket end='w'?>",
        encoding="utf-8",
    )

    # Pittsburgh, PA (Western Hemisphere: negative longitude MUST stay West, never East/China!)
    write_gps_exif(arw_path, lat=40.446109, lon=-80.012289, raw_mode="sidecar_xmp")
    parsed_pgh = meta_h.parse_xmp_sidecar(xmp_path)
    assert parsed_pgh["gps_lat"] == pytest.approx(40.446109, abs=1e-4)
    assert parsed_pgh["gps_lon"] == pytest.approx(-80.012289, abs=1e-4)

    # Buenos Aires (Southern + Western Hemisphere)
    write_gps_exif(arw_path, lat=-34.603722, lon=-58.381592, raw_mode="sidecar_xmp")
    parsed_ba = meta_h.parse_xmp_sidecar(xmp_path)
    assert parsed_ba["gps_lat"] == pytest.approx(-34.603722, abs=1e-4)
    assert parsed_ba["gps_lon"] == pytest.approx(-58.381592, abs=1e-4)

    # 2. Batch creation of a brand-new .xmp sidecar (-o %d%f.xmp) on a TIFF-based RAW
    arw_new = tmp_path / "DSC02415.ARW"
    Image.new("RGB", (16, 16), (60, 80, 100)).save(arw_new, "TIFF")
    ok, failed = write_gps_exif_batch([(1, arw_new)], lat=40.446109, lon=-80.012289)
    assert len(ok) == 1 and not failed
    parsed_new = meta_h.parse_xmp_sidecar(tmp_path / "DSC02415.xmp")
    assert parsed_new["gps_lat"] == pytest.approx(40.446109, abs=1e-4)
    assert parsed_new["gps_lon"] == pytest.approx(-80.012289, abs=1e-4)
