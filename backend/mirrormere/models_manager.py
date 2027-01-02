"""Transparent SHA-256 Local AI Model Manager (`DATA_DIR/models/{category}/`).

Provides an explicit, inspectable catalog of optional local ONNX models (RAW AI denoise,
segmentation/depth masks, pet detection/Re-ID, and vision) with strict Global Offline Mode
enforcement, atomic `.tmp` downloads, mandatory SHA-256 integrity verification (deleting
corrupt downloads immediately on mismatch), sibling LightCraft/Rawmakase `denoise-model.json`
manifests, custom local `.onnx` installation, verification, and removal.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

ModelCategory = Literal["denoise", "masks", "pets", "vision"]
VALID_MODEL_CATEGORIES: frozenset[str] = frozenset({"denoise", "masks", "pets", "vision"})

_DOWNLOAD_CHUNK_BYTES = 256 * 1024  # 256 KiB streaming chunks
_SAFE_ID_RE = re.compile(r"[^a-z0-9._-]+")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_REGISTRY_LOCK = threading.Lock()


class ModelManagerError(RuntimeError):
    """Base error raised by the local model manager."""


class OfflineModeError(PermissionError):
    """Raised when a model download is attempted while Global Offline Mode is enabled."""


class ChecksumMismatchError(ValueError):
    """Raised when a downloaded or installed model fails SHA-256 verification."""

    def __init__(self, model_id: str, expected: str, actual: str) -> None:
        super().__init__(
            f"SHA-256 checksum mismatch for model {model_id!r}: "
            f"expected {expected}, got {actual}"
        )
        self.model_id = model_id
        self.expected = expected
        self.actual = actual


class ModelNotFoundError(KeyError):
    """Raised when a requested model_id is not present in the catalog or custom registry."""


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Typed specification for an optional downloadable local AI model."""

    id: str
    name: str
    category: ModelCategory
    filename: str
    download_url: str
    sha256: str | None
    size_bytes: int
    license_name: str
    commercial_ok: bool
    description: str
    manifest_spec: dict[str, Any] | None = None
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def to_catalog_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "filename": self.filename,
            "download_url": self.download_url,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "license_name": self.license_name,
            "commercial_ok": self.commercial_ok,
            "description": self.description,
            "manifest_spec": dict(self.manifest_spec) if self.manifest_spec is not None else None,
        }


# ============================================================================
# Curated Optional Local AI Model Catalog
# ============================================================================

_CATALOG_SPECS: tuple[ModelSpec, ...] = (
    ModelSpec(
        id="rawnind-utnet2-bayer",
        name="RawNIND UtNet2 Bayer",
        category="denoise",
        filename="rawnind_utnet2_bayer.onnx",
        download_url=(
            "https://huggingface.co/AyedaOk/rawlab-models/resolve/main/"
            "models/rawdenoise-nind/1.0/model_bayer.onnx"
        ),
        sha256="da27509dab6a2915da67e988acd86cf71f9d5bbc8d1aa0ed32933578a887b901",
        size_bytes=31_056_425,
        license_name="CC-BY-4.0",
        commercial_ok=True,
        description=(
            "RawNIND UtNet2 Bayer Joint Demosaic + Denoise (31 MB, linear 4-channel RGGB "
            "sensor-level noise reduction with clipped-highlight protection)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "rawnind-utnet2-bayer",
            "name": "RawNIND UtNet2 Bayer",
            "model_file": "rawnind_utnet2_bayer.onnx",
            "task": "joint_demosaic_denoise",
            "architecture": "utnet2",
            "sensor_type": "bayer",
            "cfa_layout": "rggb_4ch",
            "input_channels": 4,
            "output_channels": 3,
            "input_layout": "NCHW",
            "tile_size": 512,
            "tile_overlap": 64,
            "scale_factor": 2,
            "linear_input": True,
            "linear_output": True,
            "output_scale": "match_gain",
            "clipped_radius": 8,
            "license": "CC-BY-4.0",
        },
        aliases=("rawnind_utnet2.onnx",),
    ),
    ModelSpec(
        id="okeinla-v1.2-bayer",
        name="Okeinla 1.2 NAFNet (Heavy Bayer)",
        category="denoise",
        filename="okeinla_v1_2_bayer.onnx",
        download_url=(
            "https://huggingface.co/AyedaOk/rawlab-models/resolve/main/"
            "models/rawdenoise-okeinla-v1.2/1.2/model_bayer.onnx"
        ),
        sha256="7ea8dc9e562eb554e11ad808f551bdc8989258e222bb3846c23d21ce8acf9543",
        size_bytes=117_179_233,
        license_name="GPL-3.0",
        commercial_ok=True,
        description=(
            "Okeinla 1.2 NAFNet Joint Bayer Demosaic + Denoise (112 MB, flagship high-ISO "
            "RAW model derived from RawNIND — strongest open-source alternative to DeepPRIME)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "okeinla-v1.2-bayer",
            "name": "Okeinla 1.2 NAFNet (Heavy Bayer)",
            "model_file": "okeinla_v1_2_bayer.onnx",
            "task": "joint_demosaic_denoise",
            "architecture": "nafnet",
            "sensor_type": "bayer",
            "cfa_layout": "rggb_4ch",
            "input_channels": 4,
            "output_channels": 3,
            "input_layout": "NCHW",
            "tile_size": 512,
            "tile_overlap": 64,
            "scale_factor": 2,
            "linear_input": True,
            "linear_output": True,
            "output_scale": "match_gain",
            "clipped_radius": 8,
            "license": "GPL-3.0",
        },
        aliases=("okeinla_v1.2.onnx", "model_bayer_okeinla.onnx"),
    ),
    ModelSpec(
        id="rawforge-treenet-heavy",
        name="RawForge TreeNet Heavy (Linear RGB)",
        category="denoise",
        filename="rawforge_treenet_heavy.onnx",
        download_url=(
            "https://huggingface.co/AyedaOk/rawlab-models/resolve/main/"
            "models/rawdenoise-rawforge-shadowweightedl1-heavy/1.0/model.onnx"
        ),
        sha256="0074e2f7bec359c613305811c2c4e7123f738010fb3a98ce67044c48ecfc0129",
        size_bytes=21_863_084,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "RawForge TreeNet Heavy ISO-conditioned linear RGB RAW Denoise model for extreme "
            "high-ISO low-light photography (works on Bayer, X-Trans, and standard photos)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "rawforge-treenet-heavy",
            "name": "RawForge TreeNet Heavy (Linear RGB)",
            "model_file": "rawforge_treenet_heavy.onnx",
            "task": "denoise",
            "architecture": "treenet_heavy",
            "sensor_type": "rgb",
            "cfa_layout": "rgb_3ch",
            "input_channels": 3,
            "output_channels": 3,
            "input_layout": "NCHW",
            "input_colorspace": "lin_rec2020",
            "output_scale": "none",
            "tile_size": 256,
            "tile_overlap": 64,
            "scale_factor": 1,
            "linear_input": True,
            "linear_output": True,
            "clipped_radius": 8,
            "license": "MIT",
        },
        aliases=("TreeNetDenoiseHeavy.onnx",),
    ),
    ModelSpec(
        id="rawforge-treenet-xtrans",
        name="RawForge TreeNet Standard (Bayer & X-Trans)",
        category="denoise",
        filename="rawforge_treenet_xtrans.onnx",
        download_url=(
            "https://huggingface.co/AyedaOk/rawlab-models/resolve/main/"
            "models/rawdenoise-rawforge-shadowweightedl1/1.0/model.onnx"
        ),
        sha256="76a07047a33dba3fa27330cec483b43bb57ecb1c1f10db8d979355ce110e34c9",
        size_bytes=10_073_980,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "Fast ISO-conditioned RawForge TreeNet linear RGB denoiser compatible with "
            "Fujifilm X-Trans, Sony/Canon/Nikon Bayer RAWs, and JPEGs."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "rawforge-treenet-xtrans",
            "name": "RawForge TreeNet Standard (Bayer & X-Trans)",
            "model_file": "rawforge_treenet_xtrans.onnx",
            "task": "denoise",
            "architecture": "treenet",
            "sensor_type": "rgb",
            "cfa_layout": "rgb_3ch",
            "input_channels": 3,
            "output_channels": 3,
            "input_layout": "NCHW",
            "input_colorspace": "lin_rec2020",
            "output_scale": "none",
            "tile_size": 256,
            "tile_overlap": 64,
            "scale_factor": 1,
            "linear_input": True,
            "linear_output": True,
            "clipped_radius": 8,
            "license": "MIT",
        },
        aliases=("TreeNetDenoiseXTrans.onnx",),
    ),
    ModelSpec(
        id="rawforge-deblur",
        name="RawForge DeepSharpen / Deblur",
        category="denoise",
        filename="rawforge_deblur.onnx",
        download_url=(
            "https://huggingface.co/AyedaOk/rawlab-models/resolve/main/"
            "models/rawdenoise-rawforge-deblur-deep-24/1.0/model.onnx"
        ),
        sha256="4b714af59026352990f5cc1b84af5dc01cf4a66abd0b5f8d845b0c43d99511a7",
        size_bytes=9_961_220,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "RawForge DeepSharpen optical deblur and deep sharpening model for soft lenses "
            "and slight handheld camera shake."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "rawforge-deblur",
            "name": "RawForge DeepSharpen / Deblur",
            "model_file": "rawforge_deblur.onnx",
            "task": "deblur",
            "architecture": "deep_sharpen",
            "sensor_type": "rgb",
            "cfa_layout": "rgb_3ch",
            "input_channels": 3,
            "output_channels": 3,
            "input_layout": "NCHW",
            "input_colorspace": "lin_rec2020",
            "output_scale": "none",
            "tile_size": 256,
            "tile_overlap": 64,
            "scale_factor": 1,
            "linear_input": True,
            "linear_output": True,
            "license": "MIT",
        },
        aliases=("RealBlurDeblur.onnx",),
    ),
    ModelSpec(
        id="birefnet-lite",
        name="BiRefNet Lite (Subject / Background Mask)",
        category="masks",
        filename="birefnet_lite.onnx",
        download_url=(
            "https://huggingface.co/onnx-community/BiRefNet_lite/resolve/main/"
            "onnx/model.onnx"
        ),
        sha256=None,
        size_bytes=224_005_088,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "High-resolution subject and background AI segmentation mask model (CPU ONNX, 0 MiB VRAM)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "birefnet-lite",
            "model_file": "birefnet_lite.onnx",
            "task": "subject_segmentation",
            "input_size": [1024, 1024],
            "license": "MIT",
        },
        aliases=("BiRefNet_lite.onnx",),
    ),
    ModelSpec(
        id="depth-anything-v2-small",
        name="Depth Anything V2 Small",
        category="masks",
        filename="depth_anything_v2_small.onnx",
        download_url=(
            "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/"
            "onnx/model.onnx"
        ),
        sha256=None,
        size_bytes=99_060_839,
        license_name="Apache-2.0",
        commercial_ok=True,
        description=(
            "Monocular depth estimation model for depth-foreground/background masks and "
            "synthetic lens blur."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "depth-anything-v2-small",
            "model_file": "depth_anything_v2_small.onnx",
            "task": "monocular_depth",
            "input_size": [518, 518],
            "license": "Apache-2.0",
        },
        aliases=("depth_anything_v2_vits.onnx",),
    ),
    ModelSpec(
        id="mobilesam-encoder",
        name="MobileSAM Image Encoder",
        category="masks",
        filename="mobilesam_encoder.onnx",
        download_url=(
            "https://huggingface.co/Acly/MobileSAM/resolve/main/"
            "mobile_sam_image_encoder.onnx"
        ),
        sha256=None,
        size_bytes=28_157_093,
        license_name="Apache-2.0",
        commercial_ok=True,
        description=(
            "MobileSAM ViT-Tiny image encoder for fast CPU interactive click-to-segment "
            "local masks."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "mobilesam-encoder",
            "model_file": "mobilesam_encoder.onnx",
            "task": "interactive_mask_encoder",
            "input_size": [1024, 1024],
            "license": "Apache-2.0",
        },
        aliases=("mobile_sam_encoder.onnx", "mobile_sam_image_encoder.onnx"),
    ),
    ModelSpec(
        id="mobilesam-decoder",
        name="MobileSAM Prompt Decoder",
        category="masks",
        filename="mobilesam_decoder.onnx",
        download_url=(
            "https://huggingface.co/Acly/MobileSAM/resolve/main/"
            "sam_mask_decoder_single.onnx"
        ),
        sha256=None,
        size_bytes=16_501_323,
        license_name="Apache-2.0",
        commercial_ok=True,
        description=(
            "MobileSAM interactive prompt/point decoder paired with mobilesam-encoder "
            "for click-to-select masks in Loupe."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "mobilesam-decoder",
            "model_file": "mobilesam_decoder.onnx",
            "task": "interactive_mask_decoder",
            "license": "Apache-2.0",
        },
        aliases=("mobile_sam_decoder.onnx", "sam_mask_decoder_single.onnx"),
    ),
    ModelSpec(
        id="yolo11n-pet",
        name="YOLO11n Pet Detector (COCO Dog/Cat)",
        category="pets",
        filename="yolo11n_pet.onnx",
        download_url=(
            "https://huggingface.co/aaurelions/yolo11n.onnx/resolve/main/yolo11n.onnx"
        ),
        sha256=None,
        size_bytes=10_720_346,
        license_name="AGPL-3.0",
        commercial_ok=False,
        description=(
            "Lightweight CPU ONNX YOLO11n COCO dog/cat detector for accurate pet localization."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "yolo11n-pet",
            "model_file": "yolo11n_pet.onnx",
            "task": "pet_detection",
            "classes": {"cat": 15, "dog": 16},
            "input_size": [640, 640],
            "license": "AGPL-3.0",
        },
        aliases=("yolo11n.onnx", "yolov8n.onnx", "pet_det.onnx"),
    ),
    ModelSpec(
        id="megadescriptor-pet",
        name="MegaDescriptor Pet Re-ID",
        category="pets",
        filename="megadescriptor_pet.onnx",
        download_url=(
            "https://huggingface.co/modiegimorudu/megadescriptor-t224-onnx/resolve/main/"
            "model.onnx"
        ),
        sha256=None,
        size_bytes=112_809_664,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "Individual animal/pet re-identification embedding backbone (CPU ONNX, 0 MiB VRAM)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "megadescriptor-pet",
            "model_file": "megadescriptor_pet.onnx",
            "task": "pet_reid_embedding",
            "input_size": [224, 224],
            "license": "MIT",
        },
        aliases=("megadescriptor.onnx", "pet_reid.onnx"),
    ),
    ModelSpec(
        id="clip-vit-b32-vision",
        name="CLIP ViT-B/32 Vision Encoder",
        category="vision",
        filename="clip_vit_b32_vision.onnx",
        download_url=(
            "https://huggingface.co/Qdrant/clip-ViT-B-32-vision/resolve/main/"
            "model.onnx"
        ),
        sha256=None,
        size_bytes=351_686_194,
        license_name="MIT",
        commercial_ok=True,
        description=(
            "512-d local visual similarity and semantic image search encoder (CPU ONNX)."
        ),
        manifest_spec={
            "schema_version": 1,
            "id": "clip-vit-b32-vision",
            "model_file": "clip_vit_b32_vision.onnx",
            "task": "visual_embedding",
            "embedding_dim": 512,
            "input_size": [224, 224],
            "license": "MIT",
        },
        aliases=("clip_vision.onnx",),
    ),
)

MODEL_CATALOG: dict[str, ModelSpec] = {spec.id: spec for spec in _CATALOG_SPECS}


# ============================================================================
# Internal Path, Registry, Hashing & Atomic IO Helpers
# ============================================================================


def _models_root(data_dir: Path) -> Path:
    return Path(data_dir).expanduser().resolve() / "models"


def _custom_registry_path(data_dir: Path) -> Path:
    return _models_root(data_dir) / "custom_registry.json"


def _sha256_sidecar_path(model_path: Path) -> Path:
    return model_path.with_name(f"{model_path.name}.sha256")


def _per_model_manifest_path(model_path: Path) -> Path:
    return model_path.with_name(f"{model_path.stem}.manifest.json")


def _read_recorded_sha256(model_path: Path) -> str | None:
    sidecar = _sha256_sidecar_path(model_path)
    if not sidecar.is_file():
        return None
    try:
        token = sidecar.read_text(encoding="utf-8").strip().split()[0].lower()
    except (OSError, IndexError):
        return None
    return token if _SHA256_HEX_RE.fullmatch(token) else None


def _write_text_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".tmp.{target.name}.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise


def _compute_file_sha256_readonly(path: Path) -> str:
    """Compute SHA-256 hex digest opening source strictly O_RDONLY."""
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, open_flags)
    try:
        hasher = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as fh:
            while True:
                chunk = fh.read(_DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()
    finally:
        os.close(fd)


def _load_custom_registry(data_dir: Path) -> dict[str, dict[str, Any]]:
    reg_path = _custom_registry_path(data_dir)
    if not reg_path.is_file():
        return {}
    try:
        parsed = json.loads(reg_path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            return {
                str(k): dict(v)
                for k, v in parsed.items()
                if isinstance(k, str) and isinstance(v, dict)
            }
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read custom model registry %s: %s", reg_path, exc)
    return {}


def _save_custom_registry(data_dir: Path, registry: dict[str, dict[str, Any]]) -> None:
    reg_path = _custom_registry_path(data_dir)
    payload = json.dumps(registry, indent=2, sort_keys=True) + "\n"
    _write_text_atomic(reg_path, payload)


def _validate_download_url(url: str) -> str:
    cleaned = str(url).strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("https", "http"):
        raise ValueError(f"Unsupported model download URL scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Model download URL must include a hostname")
    # Block cloud metadata / link-local addresses
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if ip.is_link_local or str(ip) == "169.254.169.254":
            raise ValueError(f"Blocked link-local / metadata download host: {host}")
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise
    return cleaned


def _write_model_manifests(
    target_path: Path,
    *,
    category: str,
    model_id: str,
    sha256: str,
    manifest_spec: dict[str, Any] | None,
) -> Path | None:
    """Write per-model manifest and sibling LightCraft/Rawmakase `denoise-model.json`."""
    spec_payload: dict[str, Any] = dict(manifest_spec) if manifest_spec else {}
    spec_payload.setdefault("schema_version", 1)
    spec_payload["id"] = model_id
    spec_payload["model_file"] = target_path.name
    spec_payload["sha256"] = sha256
    spec_payload["installed_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    per_model = _per_model_manifest_path(target_path)
    encoded = json.dumps(spec_payload, indent=2, sort_keys=True) + "\n"
    _write_text_atomic(per_model, encoded)

    if category == "denoise":
        sibling_denoise = target_path.parent / "denoise-model.json"
        _write_text_atomic(sibling_denoise, encoded)
        return sibling_denoise
    return per_model


def _refresh_denoise_sibling_manifest_after_remove(denoise_dir: Path, removed_id: str) -> None:
    """Update or remove `denoise-model.json` if it pointed to a removed denoise model."""
    sibling = denoise_dir / "denoise-model.json"
    if not sibling.is_file():
        return
    try:
        current = json.loads(sibling.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        current = {}
    if isinstance(current, dict) and current.get("id") != removed_id:
        return

    # Repoint to another remaining installed denoise manifest if present
    for candidate in sorted(denoise_dir.glob("*.manifest.json")):
        try:
            other = json.loads(candidate.read_text(encoding="utf-8"))
            other_file = other.get("model_file") if isinstance(other, dict) else None
            if other_file and (denoise_dir / str(other_file)).is_file():
                _write_text_atomic(sibling, json.dumps(other, indent=2, sort_keys=True) + "\n")
                return
        except (OSError, json.JSONDecodeError):
            continue

    with contextlib.suppress(OSError):
        sibling.unlink()


def _resolve_spec_path(data_dir: Path, spec: ModelSpec) -> Path | None:
    root = _models_root(data_dir)
    cat_dir = (root / spec.category).resolve()
    if not cat_dir.is_relative_to(root) or not cat_dir.is_dir():
        return None
    for name in (spec.filename, *spec.aliases):
        candidate = (cat_dir / name).resolve()
        if (
            candidate.is_relative_to(cat_dir)
            and candidate.is_file()
            and candidate.stat().st_size > 0
        ):
            return candidate
    return None


def _build_status_entry(
    data_dir: Path,
    spec: ModelSpec,
    *,
    is_custom: bool = False,
) -> dict[str, Any]:
    installed_path = _resolve_spec_path(data_dir, spec)
    installed = installed_path is not None
    installed_size: int | None = None
    installed_sha: str | None = None
    verified: bool | None = None
    manifest_path_str: str | None = None

    if installed_path is not None:
        with contextlib.suppress(OSError):
            installed_size = int(installed_path.stat().st_size)
        installed_sha = _read_recorded_sha256(installed_path)
        if spec.sha256 and installed_sha:
            verified = installed_sha.lower() == spec.sha256.lower()
        elif installed_sha:
            verified = True
        per_manifest = _per_model_manifest_path(installed_path)
        if per_manifest.is_file():
            manifest_path_str = str(per_manifest)
        elif spec.category == "denoise" and (installed_path.parent / "denoise-model.json").is_file():
            manifest_path_str = str(installed_path.parent / "denoise-model.json")

    entry = spec.to_catalog_dict()
    entry.update(
        {
            "installed": installed,
            "installed_path": str(installed_path) if installed_path is not None else None,
            "installed_size_bytes": installed_size,
            "installed_sha256": installed_sha,
            "verified": verified,
            "manifest_path": manifest_path_str,
            "is_custom": is_custom,
        }
    )
    return entry


def _custom_entry_to_spec(model_id: str, rec: dict[str, Any]) -> ModelSpec:
    raw_cat = str(rec.get("category") or "denoise").strip().lower()
    cat: ModelCategory = raw_cat if raw_cat in VALID_MODEL_CATEGORIES else "denoise"  # type: ignore[assignment]
    return ModelSpec(
        id=model_id,
        name=str(rec.get("name") or model_id),
        category=cat,
        filename=str(rec.get("filename") or f"{model_id}.onnx"),
        download_url=str(rec.get("download_url") or ""),
        sha256=str(rec["sha256"]).lower() if rec.get("sha256") else None,
        size_bytes=int(rec.get("size_bytes") or 0),
        license_name=str(rec.get("license_name") or "Custom"),
        commercial_ok=bool(rec.get("commercial_ok", True)),
        description=str(rec.get("description") or "User-installed local ONNX model."),
        manifest_spec=rec.get("manifest_spec") if isinstance(rec.get("manifest_spec"), dict) else None,
    )


# ============================================================================
# Public API
# ============================================================================


def list_models(
    data_dir: Path | str,
    *,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """List all catalog and custom local AI models with live installation metadata."""
    base = Path(data_dir)
    cat_filter = category.strip().lower() if category else None
    if cat_filter is not None and cat_filter not in VALID_MODEL_CATEGORIES:
        raise ValueError(
            f"Unsupported model category {category!r}; expected one of {sorted(VALID_MODEL_CATEGORIES)}"
        )

    items: list[dict[str, Any]] = []
    for spec in _CATALOG_SPECS:
        if cat_filter is not None and spec.category != cat_filter:
            continue
        items.append(_build_status_entry(base, spec, is_custom=False))

    with _REGISTRY_LOCK:
        custom_reg = _load_custom_registry(base)
    for mid, rec in sorted(custom_reg.items()):
        if mid in MODEL_CATALOG:
            continue
        spec = _custom_entry_to_spec(mid, rec)
        if cat_filter is not None and spec.category != cat_filter:
            continue
        items.append(_build_status_entry(base, spec, is_custom=True))

    return items


def get_model_path(data_dir: Path | str, model_id: str) -> Path | None:
    """Resolve the verified on-disk Path for an installed catalog or custom model_id, or None."""
    base = Path(data_dir)
    cleaned_id = str(model_id).strip()
    if not cleaned_id:
        return None

    spec = MODEL_CATALOG.get(cleaned_id)
    if spec is not None:
        return _resolve_spec_path(base, spec)

    with _REGISTRY_LOCK:
        custom_reg = _load_custom_registry(base)
    rec = custom_reg.get(cleaned_id)
    if rec is not None:
        return _resolve_spec_path(base, _custom_entry_to_spec(cleaned_id, rec))
    return None


def install_model(
    data_dir: Path | str,
    model_id: str,
    *,
    offline_mode: bool = False,
    progress_cb: Callable[[int, int | None], None] | None = None,
    http_client: httpx.Client | None = None,
    expected_sha256: str | None = None,
    download_url_override: str | None = None,
    timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Download, SHA-256 verify, and atomically install a catalog model under DATA_DIR/models/{category}/.

    Strictly respects Global Offline Mode: raises `OfflineModeError` before touching the network.
    If SHA-256 mismatches, deletes the `.tmp` download immediately and raises `ChecksumMismatchError`.
    """
    base = Path(data_dir)
    cleaned_id = str(model_id).strip()
    spec = MODEL_CATALOG.get(cleaned_id)
    if spec is None:
        raise ModelNotFoundError(f"Unknown model_id: {model_id!r}")

    if offline_mode:
        raise OfflineModeError(
            f"Global Offline Mode is enabled; refusing to download model {cleaned_id!r}."
        )

    url = _validate_download_url(download_url_override or spec.download_url)
    pinned_sha = (expected_sha256 if expected_sha256 is not None else spec.sha256)
    if pinned_sha is not None:
        pinned_sha = pinned_sha.strip().lower()
        if pinned_sha and not _SHA256_HEX_RE.fullmatch(pinned_sha):
            raise ValueError(f"Invalid expected SHA-256 digest: {pinned_sha!r}")

    models_root = _models_root(base)
    cat_dir = (models_root / spec.category).resolve()
    if not cat_dir.is_relative_to(models_root):
        raise ValueError(f"Unsafe model category path: {spec.category!r}")
    cat_dir.mkdir(parents=True, exist_ok=True)

    target_path = (cat_dir / spec.filename).resolve()
    if not target_path.is_relative_to(cat_dir):
        raise ValueError(f"Unsafe model filename: {spec.filename!r}")

    tmp_path = cat_dir / f".tmp.{spec.filename}.{os.getpid()}.{threading.get_ident()}"
    owns_client = http_client is None
    client = (
        http_client
        if http_client is not None
        else httpx.Client(follow_redirects=True, timeout=httpx.Timeout(timeout_sec, connect=15.0))
    )

    hasher = hashlib.sha256()
    bytes_written = 0
    try:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            total_header = resp.headers.get("content-length")
            total_bytes: int | None = None
            if total_header and total_header.strip().isdigit():
                total_bytes = int(total_header.strip())
            elif spec.size_bytes > 0:
                total_bytes = spec.size_bytes

            with open(tmp_path, "wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=_DOWNLOAD_CHUNK_BYTES):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    hasher.update(chunk)
                    bytes_written += len(chunk)
                    if progress_cb is not None:
                        progress_cb(bytes_written, total_bytes)
                fh.flush()
                os.fsync(fh.fileno())

        if bytes_written <= 0:
            raise ModelManagerError(f"Downloaded empty payload for model {cleaned_id!r}")

        actual_sha = hasher.hexdigest().lower()
        if pinned_sha and actual_sha != pinned_sha:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise ChecksumMismatchError(cleaned_id, pinned_sha, actual_sha)

        os.replace(tmp_path, target_path)
        _write_text_atomic(_sha256_sidecar_path(target_path), f"{actual_sha}  {target_path.name}\n")
        _write_model_manifests(
            target_path,
            category=spec.category,
            model_id=spec.id,
            sha256=actual_sha,
            manifest_spec=spec.manifest_spec,
        )
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise
    finally:
        if owns_client:
            client.close()

    status = _build_status_entry(base, spec, is_custom=False)
    status["installed_sha256"] = actual_sha
    status["verified"] = True
    return status


def install_custom_model_file(
    data_dir: Path | str,
    onnx_path: Path | str,
    manifest_path: Path | str | None = None,
    *,
    category: ModelCategory = "denoise",
    model_id: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Install a user-supplied local `.onnx` file (plus optional manifest JSON) atomically."""
    base = Path(data_dir)
    if category not in VALID_MODEL_CATEGORIES:
        raise ValueError(
            f"Unsupported model category {category!r}; expected one of {sorted(VALID_MODEL_CATEGORIES)}"
        )

    src_onnx = Path(onnx_path).expanduser().resolve()
    if not src_onnx.is_file():
        raise FileNotFoundError(f"ONNX model file not found: {src_onnx}")
    if src_onnx.stat().st_size <= 0:
        raise ValueError(f"ONNX model file is empty: {src_onnx}")
    if src_onnx.suffix.lower() != ".onnx":
        raise ValueError(f"Expected a .onnx file, got {src_onnx.name!r}")

    parsed_manifest: dict[str, Any] | None = None
    if manifest_path is not None:
        src_manifest = Path(manifest_path).expanduser().resolve()
        if not src_manifest.is_file():
            raise FileNotFoundError(f"Manifest JSON file not found: {src_manifest}")
        try:
            raw_obj = json.loads(src_manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid manifest JSON at {src_manifest}: {exc}") from exc
        if not isinstance(raw_obj, dict):
            raise ValueError("Manifest JSON must be a JSON object")
        parsed_manifest = raw_obj

    safe_filename = _SAFE_FILENAME_RE.sub("_", src_onnx.name).strip("._")
    if not safe_filename.lower().endswith(".onnx"):
        safe_filename = f"{safe_filename}.onnx"

    raw_id = (
        model_id
        or (str(parsed_manifest.get("id")) if parsed_manifest and parsed_manifest.get("id") else None)
        or f"custom-{src_onnx.stem.lower()}"
    )
    clean_id = _SAFE_ID_RE.sub("-", raw_id.strip().lower()).strip("-._")
    if not clean_id:
        clean_id = "custom-model"
    if clean_id in MODEL_CATALOG:
        clean_id = f"custom-{clean_id}"

    display_name = (
        name
        or (str(parsed_manifest.get("name")) if parsed_manifest and parsed_manifest.get("name") else None)
        or src_onnx.stem
    )

    models_root = _models_root(base)
    cat_dir = (models_root / category).resolve()
    if not cat_dir.is_relative_to(models_root):
        raise ValueError(f"Unsafe category path: {category!r}")
    cat_dir.mkdir(parents=True, exist_ok=True)

    target_path = (cat_dir / safe_filename).resolve()
    if not target_path.is_relative_to(cat_dir):
        raise ValueError(f"Unsafe target filename: {safe_filename!r}")

    tmp_path = cat_dir / f".tmp.{safe_filename}.{os.getpid()}.{threading.get_ident()}"
    hasher = hashlib.sha256()
    total_bytes = 0
    open_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    src_fd = os.open(src_onnx, open_flags)
    try:
        with os.fdopen(src_fd, "rb", closefd=False) as src_fh, open(tmp_path, "wb") as dst_fh:
            while True:
                chunk = src_fh.read(_DOWNLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                dst_fh.write(chunk)
                hasher.update(chunk)
                total_bytes += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        actual_sha = hasher.hexdigest().lower()

        # If manifest specifies a sha256, verify before installing!
        manifest_sha = (
            str(parsed_manifest.get("sha256")).strip().lower()
            if parsed_manifest and parsed_manifest.get("sha256")
            else None
        )
        if manifest_sha and _SHA256_HEX_RE.fullmatch(manifest_sha) and actual_sha != manifest_sha:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise ChecksumMismatchError(clean_id, manifest_sha, actual_sha)

        os.replace(tmp_path, target_path)
    except Exception:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()
        raise
    finally:
        os.close(src_fd)

    _write_text_atomic(_sha256_sidecar_path(target_path), f"{actual_sha}  {target_path.name}\n")
    _write_model_manifests(
        target_path,
        category=category,
        model_id=clean_id,
        sha256=actual_sha,
        manifest_spec=parsed_manifest,
    )

    record = {
        "id": clean_id,
        "name": display_name,
        "category": category,
        "filename": safe_filename,
        "download_url": "",
        "sha256": actual_sha,
        "size_bytes": total_bytes,
        "license_name": str((parsed_manifest or {}).get("license") or "Custom"),
        "commercial_ok": True,
        "description": str(
            (parsed_manifest or {}).get("description")
            or f"Custom local ONNX model ({safe_filename})."
        ),
        "manifest_spec": parsed_manifest,
    }
    with _REGISTRY_LOCK:
        reg = _load_custom_registry(base)
        reg[clean_id] = record
        _save_custom_registry(base, reg)

    spec = _custom_entry_to_spec(clean_id, record)
    status = _build_status_entry(base, spec, is_custom=True)
    status["installed_sha256"] = actual_sha
    status["verified"] = True
    return status


def verify_models(data_dir: Path | str) -> dict[str, Any]:
    """Re-hash every installed local model on disk and verify SHA-256 integrity."""
    base = Path(data_dir)
    entries = list_models(base)
    results: list[dict[str, Any]] = []
    valid_count = 0
    corrupt_count = 0

    for entry in entries:
        if not entry["installed"] or not entry["installed_path"]:
            continue
        mpath = Path(str(entry["installed_path"]))
        if not mpath.is_file():
            corrupt_count += 1
            results.append(
                {
                    "id": entry["id"],
                    "category": entry["category"],
                    "path": str(mpath),
                    "expected_sha256": entry.get("sha256") or entry.get("installed_sha256"),
                    "actual_sha256": None,
                    "valid": False,
                    "status": "missing",
                }
            )
            continue

        actual_sha = _compute_file_sha256_readonly(mpath).lower()
        catalog_sha = str(entry["sha256"]).lower() if entry.get("sha256") else None
        recorded_sha = _read_recorded_sha256(mpath)
        expected = catalog_sha or recorded_sha

        if expected is None:
            valid = True
            status_word = "unpinned_ok"
            valid_count += 1
        elif actual_sha == expected:
            valid = True
            status_word = "ok"
            valid_count += 1
        else:
            valid = False
            status_word = "checksum_mismatch"
            corrupt_count += 1

        results.append(
            {
                "id": entry["id"],
                "category": entry["category"],
                "path": str(mpath),
                "expected_sha256": expected,
                "actual_sha256": actual_sha,
                "valid": valid,
                "status": status_word,
            }
        )

    return {
        "ok": corrupt_count == 0,
        "checked_count": len(results),
        "valid_count": valid_count,
        "corrupt_count": corrupt_count,
        "results": results,
    }


def remove_model(data_dir: Path | str, model_id: str) -> dict[str, Any]:
    """Remove an installed catalog or custom local AI model and its sidecar metadata."""
    base = Path(data_dir)
    cleaned_id = str(model_id).strip()
    is_custom = False

    spec = MODEL_CATALOG.get(cleaned_id)
    if spec is None:
        with _REGISTRY_LOCK:
            reg = _load_custom_registry(base)
        rec = reg.get(cleaned_id)
        if rec is None:
            raise ModelNotFoundError(f"Unknown model_id: {model_id!r}")
        spec = _custom_entry_to_spec(cleaned_id, rec)
        is_custom = True

    installed_path = _resolve_spec_path(base, spec)
    freed_bytes = 0
    removed = False

    if installed_path is not None and installed_path.is_file():
        with contextlib.suppress(OSError):
            freed_bytes = int(installed_path.stat().st_size)
        installed_path.unlink()
        removed = True

        for side in (_sha256_sidecar_path(installed_path), _per_model_manifest_path(installed_path)):
            with contextlib.suppress(OSError):
                if side.is_file():
                    side.unlink()

        if spec.category == "denoise":
            _refresh_denoise_sibling_manifest_after_remove(installed_path.parent, cleaned_id)

    if is_custom:
        with _REGISTRY_LOCK:
            reg = _load_custom_registry(base)
            if cleaned_id in reg:
                reg.pop(cleaned_id, None)
                _save_custom_registry(base, reg)
                removed = True

    return {
        "id": cleaned_id,
        "category": spec.category,
        "removed": removed,
        "freed_bytes": freed_bytes,
    }
