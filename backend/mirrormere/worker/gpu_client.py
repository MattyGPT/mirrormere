"""Remote GPU compute accelerator worker (e.g. ProArt RTX 4070 accelerating Homelab over Tailscale).

Polls a primary Mirrormere server over outbound HTTPS/HTTP using an admin device bearer token,
claims `batch_export_asset` and `raw_ai_denoise` jobs, downloads source RAWs to temporary scratch,
runs CUDA ONNX denoising + 32-bit linear rendering locally, and streams results back cleanly.
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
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
_LLAMA_UNLOAD_LOCK = threading.Lock()


def _detect_host_ram_gib() -> float:
    """Return total host RAM in GiB (best-effort, Linux /proc/meminfo or sysconf)."""
    with contextlib.suppress(Exception):
        if hasattr(os, "sysconf"):
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
                return (pages * page_size) / float(1024**3)
    return 8.0


def default_gpu_worker_concurrency(*, cuda_available: bool, coreml_available: bool = False) -> int:
    """Pick optimal pipelined concurrency for remote GPU worker.

    With pipelined threads, Tailscale download + LibRaw decode + CPU post-processing/encoding/upload
    overlap cleanly around 1 dedicated warm CUDA/CoreML session (preventing GPU idle gaps and memory spikes).
    """
    raw = os.environ.get("MIRRORMERE_GPU_CONCURRENCY", "").strip()
    if raw:
        with contextlib.suppress(ValueError):
            return max(1, min(8, int(raw)))
    cpus = os.cpu_count() or 4
    ram_gib = _detect_host_ram_gib()
    if cuda_available:
        if cpus >= 8 and ram_gib >= 24.0:
            return 4
        if cpus >= 4 and ram_gib >= 12.0:
            return 2
        return 1
    if coreml_available:
        if cpus >= 8 and ram_gib >= 16.0:
            return 2
        return 1
    return 1


def detect_local_gpu_capabilities(data_dir: Path | None = None) -> dict[str, Any]:
    """Probe local NVIDIA/Apple Silicon GPU, ONNX Runtime execution providers, and installed denoise models."""
    gpu_name: str | None = None
    vram_mb: int | None = None
    free_vram_mb: int | None = None

    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        with contextlib.suppress(Exception):
            proc = subprocess.run(
                [
                    nvidia_smi,
                    "--query-gpu=name,memory.total,memory.free",
                    "--format=csv,noheader,nounits",
                ],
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
                if len(parts) >= 3:
                    with contextlib.suppress(ValueError):
                        free_vram_mb = int(float(parts[2]))

    providers: list[str] = []
    cuda_available = False
    coreml_available = False
    with contextlib.suppress(Exception):
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            with contextlib.suppress(Exception):
                ort.preload_dlls()
        providers = list(ort.get_available_providers())
        cuda_available = "CUDAExecutionProvider" in providers
        coreml_available = "CoreMLExecutionProvider" in providers

    if gpu_name is None and sys.platform == "darwin" and platform.machine().lower() in ("arm64", "aarch64"):
        chip = "Apple Silicon"
        sysctl = shutil.which("sysctl")
        if sysctl:
            with contextlib.suppress(Exception):
                proc = subprocess.run(
                    [sysctl, "-n", "machdep.cpu.brand_string"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    chip = proc.stdout.strip()
        gpu_name = f"{chip} ({'CoreML' if coreml_available else 'Unified'})"
        vram_mb = max(2048, int(round(_detect_host_ram_gib() * 1024 * 0.75)))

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
        "free_vram_mb": free_vram_mb,
        "cuda_available": cuda_available,
        "coreml_available": coreml_available,
        "providers": providers,
        "models": models,
    }


def _query_local_free_vram_mb() -> int | None:
    """Fast probe of free CUDA VRAM in MiB via nvidia-smi (returns None if unavailable)."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None
    with contextlib.suppress(Exception):
        proc = subprocess.run(
            [nvidia_smi, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return int(float(proc.stdout.strip().splitlines()[0].strip()))
    return None


def release_local_llama_vram(
    *,
    min_free_mb: int = 2500,
    llama_base_url: str | None = None,
) -> list[str]:
    """Unload any loaded local llama-server router model when CUDA VRAM is tight before RAW denoise.

    Opt out via `MIRRORMERE_AUTO_UNLOAD_LLAMA=0`. Safe no-op if llama-server is not running,
    does not expose the router `/models/unload` endpoint, or VRAM already has >= `min_free_mb` free.
    """
    flag = os.environ.get("MIRRORMERE_AUTO_UNLOAD_LLAMA", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return []

    with _LLAMA_UNLOAD_LOCK:
        free_mb = _query_local_free_vram_mb()
        if free_mb is None or free_mb >= min_free_mb:
            return []

        base_url = (
            llama_base_url
            or os.environ.get("MIRRORMERE_LOCAL_LLAMA_URL")
            or "http://127.0.0.1:1234"
        ).rstrip("/")
        unloaded: list[str] = []
        with (
            contextlib.suppress(Exception),
            httpx.Client(timeout=httpx.Timeout(connect=1.5, read=4.0, write=2.0, pool=1.5)) as c,
        ):
            resp = c.get(f"{base_url}/models")
            if resp.status_code != 200:
                return []
            data = resp.json()
            entries = data.get("data") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                return []
            loaded_ids = [
                str(entry["id"])
                for entry in entries
                if isinstance(entry, dict)
                and entry.get("id")
                and isinstance(entry.get("status"), dict)
                and str(entry["status"].get("value") or "").lower() == "loaded"
            ]
            for mid in loaded_ids:
                uresp = c.post(f"{base_url}/models/unload", json={"model": mid})
                if uresp.status_code == 200:
                    unloaded.append(mid)
        if unloaded:
            time.sleep(0.5)
            after_mb = _query_local_free_vram_mb()
            logger.info(
                "Unloaded local llama-server model(s) %s to free VRAM for CUDA RAW denoise "
                "(free VRAM: %s MiB -> %s MiB)",
                ", ".join(unloaded),
                free_mb,
                after_mb,
            )
        return unloaded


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
        heartbeat_interval_s: float = 5.0,
        concurrency: int | None = None,
        idle_vram_release_s: float = 6.0,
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
        self.concurrency = max(
            1,
            min(
                8,
                int(concurrency)
                if concurrency is not None
                else default_gpu_worker_concurrency(
                    cuda_available=bool(self.caps["cuda_available"]),
                    coreml_available=bool(self.caps.get("coreml_available")),
                ),
            ),
        )
        self.idle_vram_release_s = max(1.0, float(idle_vram_release_s))
        self.stop_event = threading.Event()
        self._owns_client = http_client is None
        self._client = http_client or self._new_http_client()
        self._active_lock = threading.Lock()
        self._active_job_ids: set[int] = set()
        self._last_job_activity_mono: float = time.monotonic()
        self._hb_lock = threading.Lock()
        self._hb_thread: threading.Thread | None = None

    def _new_http_client(self, *, short_timeout: bool = False) -> httpx.Client:
        timeout = (
            httpx.Timeout(connect=5.0, read=12.0, write=12.0, pool=5.0)
            if short_timeout
            else httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=10.0)
        )
        return httpx.Client(
            base_url=self.server_url,
            headers={"Authorization": f"Bearer {self.bearer_token}"},
            timeout=timeout,
        )

    @property
    def _active_job_id(self) -> int | None:
        with self._active_lock:
            return min(self._active_job_ids) if self._active_job_ids else None

    @_active_job_id.setter
    def _active_job_id(self, value: int | None) -> None:
        with self._active_lock:
            self._active_job_ids.clear()
            if value is not None:
                self._active_job_ids.add(int(value))

    def _mark_job_active(self, job_id: int) -> None:
        with self._active_lock:
            self._active_job_ids.add(int(job_id))
            self._last_job_activity_mono = time.monotonic()

    def _mark_job_done(self, job_id: int) -> None:
        with self._active_lock:
            self._active_job_ids.discard(int(job_id))
            self._last_job_activity_mono = time.monotonic()

    def close(self) -> None:
        self.stop_event.set()
        if self._hb_thread is not None and self._hb_thread.is_alive():
            self._hb_thread.join(timeout=3.0)
        with contextlib.suppress(Exception):
            from mirrormere.imaging.raw_denoise import clear_onnx_session_cache

            clear_onnx_session_cache()
        if self._owns_client:
            self._client.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {"Authorization": f"Bearer {self.bearer_token}"}
        if extra:
            base.update(extra)
        return base

    def send_heartbeat(
        self,
        *,
        client: httpx.Client | None = None,
        refresh_caps: bool = True,
    ) -> dict[str, Any] | None:
        if refresh_caps:
            self.caps = detect_local_gpu_capabilities(self.config.data_dir)
        caps = self.caps
        with self._active_lock:
            active_ids = sorted(self._active_job_ids)
        primary_active_id = active_ids[0] if active_ids else None
        payload = {
            "worker_id": self.worker_id,
            "hostname": caps["hostname"],
            "gpu_name": caps["gpu_name"],
            "vram_mb": caps["vram_mb"],
            "cuda_available": caps["cuda_available"],
            "providers": caps["providers"],
            "models": caps["models"],
            "active_job_id": primary_active_id,
        }
        target_client = client if client is not None else self._client
        resp = target_client.post(
            f"{self.server_url}/api/gpu-worker/heartbeat",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        for jid in active_ids:
            with contextlib.suppress(Exception):
                target_client.post(
                    f"{self.server_url}/api/gpu-worker/jobs/{jid}/heartbeat",
                    params={"worker_id": self.worker_id, "lease_ttl_ms": 300_000},
                    headers=self._headers(),
                )
        return resp.json()

    def _heartbeat_loop(self) -> None:
        """Background heartbeat + idle VRAM eviction loop so multi-photo batches keep leases fresh and release VRAM on idle."""
        hb_client = self._new_http_client(short_timeout=True) if self._owns_client else None
        try:
            while not self.stop_event.wait(self.heartbeat_interval_s):
                try:
                    if hb_client is not None:
                        self.send_heartbeat(client=hb_client, refresh_caps=False)
                    else:
                        with self._hb_lock:
                            self.send_heartbeat(client=self._client, refresh_caps=False)
                except Exception as exc:
                    logger.debug("GPU worker background heartbeat error: %s", exc)

                with self._active_lock:
                    is_idle = not self._active_job_ids
                    idle_for = time.monotonic() - self._last_job_activity_mono
                if is_idle and idle_for >= self.idle_vram_release_s:
                    with contextlib.suppress(Exception):
                        from mirrormere.imaging.raw_denoise import clear_onnx_session_cache

                        clear_onnx_session_cache()
        finally:
            if hb_client is not None:
                hb_client.close()

    def _claim_next_job(self, *, client: httpx.Client | None = None) -> dict[str, Any] | None:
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
        target_client = client if client is not None else self._client
        resp = target_client.post(
            f"{self.server_url}/api/gpu-worker/claim",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("job") if isinstance(data, dict) else None

    def _download_original(
        self,
        original_url: str,
        dest_path: Path,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        url = original_url if original_url.startswith("http") else f"{self.server_url}{original_url}"
        target_client = client if client is not None else self._client
        with target_client.stream("GET", url, headers=self._headers()) as resp:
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

    def _execute_batch_export(
        self,
        job: dict[str, Any],
        src_path: Path,
        *,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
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
            if self.caps["cuda_available"]:
                release_local_llama_vram()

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
            device=(
                "cuda"
                if self.caps["cuda_available"]
                else ("coreml" if self.caps.get("coreml_available") else "auto")
            ),
            data_dir=self.config.data_dir,
            append_mirrormere_exif=True,
        )

        provider_tag = f"{self.caps['hostname']}:{prov}"
        target_client = client if client is not None else self._client
        resp = target_client.post(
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

    def _execute_raw_denoise(
        self,
        job: dict[str, Any],
        src_path: Path,
        *,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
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

        device = (
            "cuda"
            if self.caps["cuda_available"]
            else ("coreml" if self.caps.get("coreml_available") else "auto")
        )
        if device == "cuda":
            release_local_llama_vram()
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
        target_client = client if client is not None else self._client

        resp = target_client.post(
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

    def run_once(self, *, client: httpx.Client | None = None) -> dict[str, Any] | None:
        """Claim and process a single job if available; returns result dict or None when idle."""
        target_client = client if client is not None else self._client
        job = self._claim_next_job(client=target_client)
        if job is None:
            return None

        job_id = int(job["job_id"])
        job_type = str(job["job_type"])
        filename = str(job.get("filename") or f"asset_{job['asset_id']}")
        self._mark_job_active(job_id)
        t0 = time.perf_counter()
        logger.info("GPU worker claimed job %d (%s) for %s", job_id, job_type, filename)

        with tempfile.TemporaryDirectory(prefix=f"mm_gpu_{job_id}_") as tmp_dir_str:
            src_path = Path(tmp_dir_str) / Path(filename).name
            try:
                self._download_original(str(job["original_url"]), src_path, client=target_client)
                if job_type == "batch_export_asset":
                    res = self._execute_batch_export(job, src_path, client=target_client)
                elif job_type == "raw_ai_denoise":
                    res = self._execute_raw_denoise(job, src_path, client=target_client)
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
                    target_client.post(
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
                self._mark_job_done(job_id)

    def _slot_loop(self, slot_idx: int) -> None:
        """One pipelined worker slot with its own HTTP client for lock-free concurrent I/O."""
        slot_client = self._new_http_client() if (self._owns_client and slot_idx > 0) else self._client
        if slot_idx > 0:
            self.stop_event.wait(0.15 * slot_idx)
        try:
            while not self.stop_event.is_set():
                try:
                    processed = self.run_once(client=slot_client)
                    if processed is not None:
                        continue  # immediately pull next photo in batch
                except Exception as exc:
                    logger.warning(
                        "GPU worker slot %d server poll error (%s); retrying...",
                        slot_idx,
                        exc,
                    )
                    self.stop_event.wait(min(10.0, self.poll_interval_s * 3))
                    continue
                self.stop_event.wait(self.poll_interval_s)
        finally:
            if slot_client is not self._client:
                slot_client.close()

    def run_forever(self) -> None:
        """Main daemon loop: warm CUDA cache + background heartbeat + N-way pipelined slots."""
        from mirrormere.imaging.raw_denoise import (
            clear_onnx_session_cache,
            set_cuda_session_caching,
        )

        logger.info(
            "Starting Mirrormere GPU worker (%s) -> %s | GPU=%s | VRAM=%s MiB (free=%s MiB) | CUDA=%s | concurrency=%d | models=%s",
            self.worker_id,
            self.server_url,
            self.caps["gpu_name"] or "CPU",
            self.caps.get("vram_mb"),
            self.caps.get("free_vram_mb"),
            self.caps["cuda_available"],
            self.concurrency,
            ",".join(self.caps["models"]),
        )
        if self.caps["cuda_available"] or self.caps.get("coreml_available"):
            set_cuda_session_caching(True)

        with contextlib.suppress(Exception):
            self.send_heartbeat(refresh_caps=True)

        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop,
            name="mirrormere-gpu-heartbeat",
            daemon=True,
        )
        self._hb_thread.start()

        slot_threads: list[threading.Thread] = []
        try:
            for idx in range(1, self.concurrency):
                t = threading.Thread(
                    target=self._slot_loop,
                    args=(idx,),
                    name=f"mirrormere-gpu-slot-{idx}",
                    daemon=True,
                )
                t.start()
                slot_threads.append(t)

            # Slot 0 runs in the main thread and also periodically refreshes local GPU caps
            last_caps_refresh = time.monotonic()
            while not self.stop_event.is_set():
                try:
                    now = time.monotonic()
                    if now - last_caps_refresh >= 60.0:
                        self.caps = detect_local_gpu_capabilities(self.config.data_dir)
                        last_caps_refresh = now
                    processed = self.run_once(client=self._client)
                    if processed is not None:
                        continue
                except Exception as exc:
                    logger.warning("GPU worker server poll error (%s); retrying...", exc)
                    self.stop_event.wait(min(10.0, self.poll_interval_s * 3))
                    continue
                self.stop_event.wait(self.poll_interval_s)
        finally:
            self.stop_event.set()
            for t in slot_threads:
                t.join(timeout=5.0)
            if self._hb_thread is not None and self._hb_thread.is_alive():
                self._hb_thread.join(timeout=3.0)
            set_cuda_session_caching(False)
            clear_onnx_session_cache()


def run_gpu_worker_cli(
    *,
    server_url: str,
    token: str | None = None,
    token_file: Path | None = None,
    worker_id: str | None = None,
    poll_interval_s: float = 2.0,
    concurrency: int | None = None,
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
        concurrency=concurrency,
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
