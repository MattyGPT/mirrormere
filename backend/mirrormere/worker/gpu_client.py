"""Remote GPU compute accelerator worker (e.g. ProArt RTX 4070 accelerating Homelab over Tailscale).

Polls a primary Mirrormere server over outbound HTTPS/HTTP using an admin device bearer token,
claims `batch_export_asset` and `raw_ai_denoise` jobs, downloads source RAWs to temporary scratch,
runs CUDA ONNX denoising + 32-bit linear rendering locally, and streams results back cleanly.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from mirrormere.config import BootstrapConfig, load_bootstrap_config
from mirrormere.models import ParametricRecipe, RenderFormat

logger = logging.getLogger(__name__)


def detect_local_gpu_capabilities(data_dir: Path | None = None) -> dict[str, Any]:
    """Probe local NVIDIA GPU, ONNX Runtime execution providers, and installed denoise models."""
    gpu_name: str | None = None
    vram_mb: int | None = None

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                first = proc.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in first.split(",")]
                if parts:
                    gpu_name = parts[0] or None
                if len(parts) >= 2:
                    with contextlib.suppress(ValueError):
                        vram_mb = int(float(parts[1]))

    providers: list[str] = []
    cuda_available = False
    with contextlib.suppress(Exception):
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            with contextlib.suppress(Exception):
                ort.preload_dlls()
        providers = list(ort.get_available_providers())
        cuda_available = "CUDAExecutionProvider" in providers

    models: list[str] = ["builtin_bm3d"]
    if data_dir is not None:
        with contextlib.suppress(Exception):
            from mirrormere.imaging.raw_denoise import discover_denoise_models

            for spec in discover_denoise_models(data_dir):
                if spec.model_id not in models:
                    models.append(spec.model_id)

    return {
        "hostname": socket.gethostname(),
        "gpu_name": gpu_name,
        "vram_mb": vram_mb,
        "cuda_available": cuda_available,
        "providers": providers,
        "models": models,
    }


class RemoteGpuWorker:
    """Outbound-polling GPU worker client that accelerates a remote Homelab Mirrormere server."""

    def __init__(
        self,
        *,
        server_url: str,
        bearer_token: str,
        config: BootstrapConfig | None = None,
        worker_id: str | None = None,
        poll_interval_s: float = 2.0,
        heartbeat_interval_s: float = 8.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.bearer_token = bearer_token.strip()
        self.config = config or load_bootstrap_config()
        self.config.ensure_directories()
        self.caps = detect_local_gpu_capabilities(self.config.data_dir)
        self.worker_id = worker_id or f"gpu:{self.caps['hostname']}"
        self.poll_interval_s = max(0.25, float(poll_interval_s))
        self.heartbeat_interval_s = max(2.0, float(heartbeat_interval_s))
        self.stop_event = threading.Event()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=self.server_url,
            headers={"Authorization": f"Bearer {self.bearer_token}"},
            timeout=httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=10.0),
        )
        self._active_job_id: int | None = None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {"Authorization": f"Bearer {self.bearer_token}"}
        if extra:
            base.update(extra)
        return base

    def send_heartbeat(self) -> dict[str, Any] | None:
        self.caps = detect_local_gpu_capabilities(self.config.data_dir)
        payload = {
            "worker_id": self.worker_id,
            "hostname": self.caps["hostname"],
            "gpu_name": self.caps["gpu_name"],
            "vram_mb": self.caps["vram_mb"],
            "cuda_available": self.caps["cuda_available"],
            "providers": self.caps["providers"],
            "models": self.caps["models"],
            "active_job_id": self._active_job_id,
        }
        resp = self._client.post(
            f"{self.server_url}/api/gpu-worker/heartbeat",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def _claim_next_job(self) -> dict[str, Any] | None:
        payload = {
            "worker_id": self.worker_id,
            "hostname": self.caps["hostname"],
            "gpu_name": self.caps["gpu_name"],
            "vram_mb": self.caps["vram_mb"],
            "cuda_available": self.caps["cuda_available"],
            "providers": self.caps["providers"],
            "models": self.caps["models"],
            "lease_ttl_ms": 300_000,
        }
        resp = self._client.post(
            f"{self.server_url}/api/gpu-worker/claim",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("job") if isinstance(data, dict) else None

    def _download_original(self, original_url: str, dest_path: Path) -> None:
        url = original_url if original_url.startswith("http") else f"{self.server_url}{original_url}"
        with self._client.stream("GET", url, headers=self._headers()) as resp:
            resp.raise_for_status()
            with open(dest_path, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                    if chunk:
                        fh.write(chunk)

    def _ensure_local_denoise_model(self, model_id: str | None) -> None:
        """Auto-install a requested catalog denoise model locally on ProArt if not yet cached."""
        clean = (model_id or "").strip()
        if not clean or clean in ("builtin_bm3d", "bm3d", "auto"):
            return
        with contextlib.suppress(Exception):
            from mirrormere.imaging.raw_denoise import resolve_denoise_model

            spec = resolve_denoise_model(clean, self.config.data_dir)
            if not spec.is_builtin and spec.onnx_path is not None and spec.onnx_path.is_file():
                return
        with contextlib.suppress(Exception):
            from mirrormere import models_manager as mm

            logger.info("Auto-syncing catalog denoise model %r onto local GPU worker...", clean)
            mm.install_model(self.config.data_dir, clean, offline_mode=False)
            self.caps = detect_local_gpu_capabilities(self.config.data_dir)

    def _execute_batch_export(self, job: dict[str, Any], src_path: Path) -> dict[str, Any]:
        from mirrormere.worker.handlers.edit_renderer import (
            render_local_file_to_encoded_bytes,
            resolve_effective_denoise_amount,
        )

        payload = job.get("payload") or {}
        recipe_dict = job.get("recipe")
        recipe = ParametricRecipe.model_validate(recipe_dict) if isinstance(recipe_dict, dict) else None
        is_raw = bool(job.get("is_raw", False))
        iso = int(job["iso"]) if job.get("iso") is not None else None

        fmt_raw = str(payload.get("format") or "jpeg").lower()
        fmt: RenderFormat = fmt_raw if fmt_raw in ("jpeg", "png", "webp") else "jpeg"  # type: ignore[assignment]
        quality = max(1, min(100, int(payload.get("quality", 92))))
        max_edge_raw = payload.get("max_edge")
        max_edge = int(max_edge_raw) if max_edge_raw is not None and int(max_edge_raw) > 0 else None

        eff_amount = resolve_effective_denoise_amount(
            str(payload.get("denoise_mode") or "iso_gated"),
            is_raw=is_raw,
            iso=iso,
            min_denoise_iso=int(payload.get("min_denoise_iso", 1600)),
            recipe=recipe,
            default_amount=float(payload.get("denoise_amount", 75.0)),
        )
        denoise_model = str(payload.get("denoise_model_id") or "").strip() or None
        if eff_amount > 1e-4:
            self._ensure_local_denoise_model(
                denoise_model or (recipe.denoise_ai_model if recipe else None)
            )

        from mirrormere.imaging.lens_optics import LensMetadata

        lens_meta = LensMetadata(
            camera_make=str(job["camera_make"]) if job.get("camera_make") else None,
            camera_model=str(job["camera_model"]) if job.get("camera_model") else None,
            lens_model=str(job["lens_model"]) if job.get("lens_model") else None,
            focal_length_mm=float(job["focal_length_mm"]) if job.get("focal_length_mm") is not None else None,
            aperture=float(job["aperture"]) if job.get("aperture") is not None else None,
            iso=iso,
        )
        rendered_bytes, _w, _h, prov, denoised = render_local_file_to_encoded_bytes(
            src_path,
            is_raw=is_raw,
            recipe=recipe,
            fmt=fmt,
            quality=quality,
            max_edge=max_edge,
            denoise_amount=eff_amount,
            denoise_model_id=denoise_model,
            iso=iso,
            lens_metadata=lens_meta,
            device="cuda" if self.caps["cuda_available"] else "auto",
            data_dir=self.config.data_dir,
            append_mirrormere_exif=True,
        )

        provider_tag = f"{self.caps['hostname']}:{prov}"
        resp = self._client.post(
            f"{self.server_url}/api/gpu-worker/jobs/{int(job['job_id'])}/upload-export",
            params={
                "worker_id": self.worker_id,
                "provider": provider_tag,
                "denoised": "true" if denoised else "false",
            },
            content=rendered_bytes,
            headers=self._headers({"Content-Type": "application/octet-stream"}),
        )
        resp.raise_for_status()
        return resp.json()

    def _execute_raw_denoise(self, job: dict[str, Any], src_path: Path) -> dict[str, Any]:
        from mirrormere.imaging.linear_pipeline import decode_image_linear_f32
        from mirrormere.imaging.raw_denoise import (
            CLIPPED_RADIUS,
            DEFAULT_DENOISE_MODEL_ID,
            _camera_rgb_to_linear_srgb,
            _extract_raw_bayer_readonly,
            _sha256_file_readonly,
            _write_npz_atomic,
            crop_unpacked_bayer_rgb,
            denoise_bayer_bm3d,
            denoise_rgb_bm3d,
            match_midtone_gain,
            protect_clipped_highlights,
            resolve_denoise_model,
            run_tiled_onnx_denoise,
        )

        t0 = time.perf_counter()
        payload = job.get("payload") or {}
        eff_model = str(payload.get("model_id") or "").strip() or DEFAULT_DENOISE_MODEL_ID
        self._ensure_local_denoise_model(eff_model)
        spec = resolve_denoise_model(eff_model, self.config.data_dir)
        is_raw = bool(job.get("is_raw", False))
        iso = int(job["iso"]) if job.get("iso") is not None else None

        ref_linear = decode_image_linear_f32(src_path, is_raw=is_raw)
        packed = None
        if is_raw:
            with contextlib.suppress(Exception):
                packed = _extract_raw_bayer_readonly(src_path)

        device = "cuda" if self.caps["cuda_available"] else "auto"
        provider_used = "cpu"
        if not spec.is_builtin and spec.onnx_path is not None:
            if spec.input_layout == "rggb_4ch" and packed is not None:
                raw_den_padded, provider_used = run_tiled_onnx_denoise(
                    packed.tensor, spec, device=device, iso=iso
                )
                rgb_cam = crop_unpacked_bayer_rgb(raw_den_padded, packed)
                denoised_raw = _camera_rgb_to_linear_srgb(rgb_cam, packed)
            else:
                rgb_nchw = np.transpose(ref_linear, (2, 0, 1))[None, ...].astype(
                    np.float32, copy=False
                )
                denoised_raw, provider_used = run_tiled_onnx_denoise(
                    rgb_nchw, spec, device=device, iso=iso
                )
        else:
            denoised_raw = (
                denoise_bayer_bm3d(packed) if packed is not None else denoise_rgb_bm3d(ref_linear)
            )

        if denoised_raw.shape[:2] != ref_linear.shape[:2]:
            import cv2

            denoised_raw = cv2.resize(
                denoised_raw,
                (ref_linear.shape[1], ref_linear.shape[0]),
                interpolation=cv2.INTER_LINEAR,
            )

        denoised_aligned, gain_scale = match_midtone_gain(denoised_raw, ref_linear)
        clipped_mask = packed.clipped_mask if packed is not None else None
        denoised_final = protect_clipped_highlights(
            denoised_aligned, ref_linear, clipped_mask=clipped_mask, radius=CLIPPED_RADIUS
        )
        f16_arr = np.clip(denoised_final, np.float32(0.0), np.float32(65504.0)).astype(np.float16)
        out_h, out_w = int(denoised_final.shape[0]), int(denoised_final.shape[1])
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000.0))

        model_sha = spec.sha256
        if not model_sha and spec.onnx_path is not None and spec.onnx_path.is_file():
            with contextlib.suppress(OSError):
                model_sha = _sha256_file_readonly(spec.onnx_path)

        npz_path = src_path.parent / "denoised.npz"
        _write_npz_atomic(
            npz_path,
            denoised_f16=f16_arr,
            gain_scale=np.array([gain_scale], dtype=np.float32),
        )
        npz_bytes = npz_path.read_bytes()
        provider_tag = f"{self.caps['hostname']}:{provider_used}"

        resp = self._client.post(
            f"{self.server_url}/api/gpu-worker/jobs/{int(job['job_id'])}/upload-denoise",
            params={
                "worker_id": self.worker_id,
                "model_id": spec.model_id,
                "width": out_w,
                "height": out_h,
                "gain_scale": float(gain_scale),
                "provider": provider_tag,
                "elapsed_ms": elapsed_ms,
                "model_sha256": model_sha,
            },
            content=npz_bytes,
            headers=self._headers({"Content-Type": "application/octet-stream"}),
        )
        resp.raise_for_status()
        return resp.json()

    def run_once(self) -> dict[str, Any] | None:
        """Claim and process a single job if available; returns result dict or None when idle."""
        job = self._claim_next_job()
        if job is None:
            return None

        job_id = int(job["job_id"])
        job_type = str(job["job_type"])
        filename = str(job.get("filename") or f"asset_{job['asset_id']}")
        self._active_job_id = job_id
        t0 = time.perf_counter()
        logger.info("GPU worker claimed job %d (%s) for %s", job_id, job_type, filename)

        with tempfile.TemporaryDirectory(prefix=f"mm_gpu_{job_id}_") as tmp_dir_str:
            src_path = Path(tmp_dir_str) / Path(filename).name
            try:
                self._download_original(str(job["original_url"]), src_path)
                if job_type == "batch_export_asset":
                    res = self._execute_batch_export(job, src_path)
                elif job_type == "raw_ai_denoise":
                    res = self._execute_raw_denoise(job, src_path)
                else:
                    raise ValueError(f"Unsupported remote GPU job_type: {job_type}")
                elapsed = time.perf_counter() - t0
                logger.info(
                    "GPU worker finished job %d (%s, %s) in %.2fs",
                    job_id,
                    job_type,
                    filename,
                    elapsed,
                )
                return res
            except Exception as exc:
                logger.warning("GPU worker failed job %d (%s): %s", job_id, filename, exc)
                with contextlib.suppress(Exception):
                    self._client.post(
                        f"{self.server_url}/api/gpu-worker/jobs/{job_id}/fail",
                        json={
                            "worker_id": self.worker_id,
                            "error_message": str(exc)[:800],
                            "fallback_to_cpu": True,
                        },
                        headers=self._headers(),
                    )
                return None
            finally:
                self._active_job_id = None

    def run_forever(self) -> None:
        """Main daemon loop: heartbeat + claim + execute with resilient backoff on network blips."""
        last_hb = 0.0
        logger.info(
            "Starting Mirrormere GPU worker (%s) -> %s | GPU=%s | CUDA=%s | models=%s",
            self.worker_id,
            self.server_url,
            self.caps["gpu_name"] or "CPU",
            self.caps["cuda_available"],
            ",".join(self.caps["models"]),
        )
        while not self.stop_event.is_set():
            now = time.monotonic()
            try:
                if now - last_hb >= self.heartbeat_interval_s:
                    self.send_heartbeat()
                    last_hb = now
                processed = self.run_once()
                if processed is not None:
                    last_hb = time.monotonic()
                    continue  # immediately check for next job in batch
            except Exception as exc:
                logger.warning("GPU worker server poll error (%s); retrying...", exc)
                self.stop_event.wait(min(10.0, self.poll_interval_s * 3))
                continue
            self.stop_event.wait(self.poll_interval_s)


def run_gpu_worker_cli(
    *,
    server_url: str,
    token: str | None = None,
    token_file: Path | None = None,
    worker_id: str | None = None,
    poll_interval_s: float = 2.0,
    once: bool = False,
) -> None:
    resolved_token = (token or os.environ.get("MIRRORMERE_GPU_TOKEN") or "").strip()
    if not resolved_token and token_file is not None and token_file.is_file():
        resolved_token = token_file.read_text(encoding="utf-8").strip()
    if not resolved_token:
        raise ValueError(
            "GPU worker requires a bearer token via --token, --token-file, or MIRRORMERE_GPU_TOKEN"
        )

    worker = RemoteGpuWorker(
        server_url=server_url,
        bearer_token=resolved_token,
        worker_id=worker_id,
        poll_interval_s=poll_interval_s,
    )

    def _handle_signal(_signum: int, _frame: Any) -> None:
        worker.stop_event.set()

    with contextlib.suppress(ValueError):
        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    try:
        if once:
            worker.send_heartbeat()
            worker.run_once()
        else:
            worker.run_forever()
    finally:
        worker.close()
