"""Sprint 2C Wave 2 Worker Tests:
- T3.1 Likeness-Grounded Nano Banana 3, Taste-Injected Edit Proposals & IPTC XMP AI Provenance
- T3.2 Pure-NumPy Personal Taste Profile & Edit-Style Learning (with locked_sliders)
- T3.3 Gated CPU Pets Re-ID & Strict Person/Pet Entity Isolation
- T3.4 Syncthing Drop-In Inbox Settle Guard & Zero-CDN / AES-256-GCM Static Web Gallery Exporter

Zero access to personal directories: all fixtures are synthetic images inside pytest tmp_path.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from cryptography.exceptions import InvalidTag
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.db.queries import visual_search as vs_q
from mirrormere.models import (
    AssetUpdateRequest,
    CloudApproveRequest,
    CollectionCreate,
    LibraryCreate,
    ParametricRecipe,
    StaticGalleryExportRequest,
    XmpExportRequest,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    execute_cloud_job,
)
from mirrormere.worker.handlers.faces import run_face_clustering
from mirrormere.worker.handlers.gallery_exporter import (
    PBKDF2_ITERATIONS,
    decrypt_gallery_binary,
    decrypt_gallery_envelope,
    derive_gallery_key,
    export_static_web_gallery,
)
from mirrormere.worker.handlers.pets import (
    DetectedPet,
    is_pet_tag_list,
    process_pet_detect,
)
from mirrormere.worker.handlers.proxies import generate_proxies_for_asset
from mirrormere.worker.handlers.scanner import (
    ingest_single_path,
    is_sync_temp_filename,
    reconcile_library,
)
from mirrormere.worker.handlers.taste_profile import (
    compute_taste_profile,
    predict_personal_style,
)
from mirrormere.worker.handlers.vlm_local import process_vlm_tag
from mirrormere.worker.handlers.xmp_exporter import (
    IPTC_TRAINED_ALGORITHMIC_MEDIA,
    export_xmp_assets,
    write_shadow_xmp,
)
from mirrormere.worker.queue import run_worker_once

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert 9 in res.applied_versions
    set_secret(
        GEMINI_API_KEY_NAME,
        "AIzaSyTESTKEY000000000000000000000009999",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    return db, cfg


def _create_gps_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (1200, 900),
    color: tuple[int, int, int] = (55, 110, 165),
    accent: tuple[int, int, int] = (225, 165, 110),
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, size[0] - 40, size[1] - 40], outline=(245, 220, 130), width=8)
    draw.ellipse(
        [size[0] // 3, size[1] // 4, (size[0] * 2) // 3, (size[1] * 3) // 4],
        fill=accent,
    )

    exif = Image.Exif()
    exif[0x010F] = camera_make
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = "2025:07:15 17:45:00"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (IFDRational(48, 1), IFDRational(8, 1), IFDRational(1375, 100))
    gps_ifd[3] = "E"
    gps_ifd[4] = (IFDRational(11, 1), IFDRational(34, 1), IFDRational(3198, 100))

    img.save(path, format="JPEG", quality=90, exif=exif.tobytes())
    return path


def _make_png_bytes(size: tuple[int, int] = (800, 600)) -> bytes:
    img = Image.new("RGB", size, color=(65, 145, 120))
    draw = ImageDraw.Draw(img)
    draw.rectangle([24, 24, size[0] - 24, size[1] - 24], outline=(255, 255, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _unit_vec(dim: int, axis: int, axis2: int | None = None, weight2: float = 0.0) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    vec[axis % dim] = 1.0
    if axis2 is not None and weight2 != 0.0:
        vec[axis2 % dim] += float(weight2)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _chmod_tree(root: Path, *, writable: bool) -> None:
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root, topdown=writable):
        p_dir = Path(dirpath)
        if writable:
            p_dir.chmod(0o755)
            for fn in filenames:
                (p_dir / fn).chmod(0o644)
        else:
            for fn in filenames:
                (p_dir / fn).chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            p_dir.chmod(
                stat.S_IRUSR
                | stat.S_IXUSR
                | stat.S_IRGRP
                | stat.S_IXGRP
                | stat.S_IROTH
                | stat.S_IXOTH
            )


def _exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool must be installed for EXIF/XMP verification"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = json.loads(proc.stdout)
    assert isinstance(rows, list) and len(rows) == 1
    return dict(rows[0])


def _assert_zero_exif_and_gps(image_bytes: bytes, tmp_path: Path, filename: str) -> None:
    probe = tmp_path / filename
    probe.write_bytes(image_bytes)
    meta = _exiftool_json(probe)
    for key in meta:
        low = key.lower()
        if low.startswith("exiftool:"):
            continue
        assert not low.startswith(("exif", "ifd0:", "ifd1:")), f"Unexpected EXIF tag leaked: {key}={meta[key]}"
        assert "gps" not in low, f"Unexpected GPS tag leaked: {key}={meta[key]}"
        assert not low.startswith("xmp"), f"Unexpected XMP tag leaked: {key}={meta[key]}"
        assert not low.startswith("iptc"), f"Unexpected IPTC tag leaked: {key}={meta[key]}"


class _LikenessCapturingTransport:
    """Mock CloudTransport capturing prompts, target frames, and likeness reference crops."""

    def __init__(self) -> None:
        self.png_bytes = _make_png_bytes((800, 600))
        self.json_calls: list[dict[str, Any]] = []
        self.cleanup_calls: list[dict[str, Any]] = []
        self.synthesis_calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.json_calls.append(
            {"model_id": model_id, "prompt": prompt, "image_count": len(images)}
        )
        return CloudJsonResponse(
            data={
                "title": "Restrained Personal Finish",
                "rationale": "Matched user taste profile.",
                "recipe": {"exposure_ev": 0.2, "contrast": 8.0, "highlights": -16.0},
            },
            input_tokens=900,
            output_tokens=180,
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
        self.cleanup_calls.append(
            {
                "model_id": model_id,
                "instruction": instruction,
                "image": (image_bytes, mime_type),
                "output_resolution": output_resolution,
                "reference_images": list(reference_images or []),
            }
        )
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=800,
            height=600,
            input_tokens=1500,
            output_tokens=200,
            image_tokens=1024,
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
        self.synthesis_calls.append(
            {
                "model_id": model_id,
                "instruction": instruction,
                "images": list(images),
                "output_resolution": output_resolution,
                "reference_images": list(reference_images or []),
            }
        )
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=800,
            height=600,
            input_tokens=2800,
            output_tokens=220,
            image_tokens=1024,
            http_status=200,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "gemini-nano-banana-3", "display_name": "Nano Banana 3"}]

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


# ---------------------------------------------------------------------------
# Test 1: T3.1 Likeness-Grounded Nano Banana 3, Taste Prompt Injection & XMP Provenance
# ---------------------------------------------------------------------------


def test_likeness_refs_nano_banana_taste_prompt_and_xmp_provenance(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "photos"
    _create_gps_jpeg(lib_root / "portrait_target.jpg", color=(60, 100, 140))
    _create_gps_jpeg(lib_root / "portrait_donor.jpg", color=(70, 110, 150))
    _create_gps_jpeg(lib_root / "portrait_sharp_ref.jpg", color=(80, 120, 160))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Studio", root_path=str(lib_root)))

    summary = reconcile_library(db, lib.id, enqueue_downstream=False)
    assert summary.files_added == 3

    with db.read_conn() as rconn:
        by_fn = {
            str(r["filename"]): int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
        }
    target_id = by_fn["portrait_target.jpg"]
    donor_id = by_fn["portrait_donor.jpg"]
    ref_asset_id = by_fn["portrait_sharp_ref.jpg"]

    # Create confirmed person with faces across target, donor, and sharp external reference photo
    person_vec = _unit_vec(512, 3).tobytes()
    with db.write_tx() as wconn:
        person = faces_q.create_person(wconn, "Elena", entity_type="person")
        fid_target = faces_q.upsert_face_detection(
            wconn,
            asset_id=target_id,
            bbox_x=0.30,
            bbox_y=0.20,
            bbox_w=0.32,
            bbox_h=0.40,
            landmarks_5pt=[[0.4, 0.3], [0.52, 0.3], [0.46, 0.42], [0.41, 0.5], [0.51, 0.5]],
            det_score=0.95,
            quality_score=0.80,
            embedding_f32=person_vec,
            eye_sharpness=45.0,
            ear_min=0.14,  # blinking on target
            is_blinking=True,
            entity_type="person",
        )
        fid_donor = faces_q.upsert_face_detection(
            wconn,
            asset_id=donor_id,
            bbox_x=0.30,
            bbox_y=0.20,
            bbox_w=0.32,
            bbox_h=0.40,
            landmarks_5pt=[[0.4, 0.3], [0.52, 0.3], [0.46, 0.42], [0.41, 0.5], [0.51, 0.5]],
            det_score=0.94,
            quality_score=0.85,
            embedding_f32=person_vec,
            eye_sharpness=95.0,
            ear_min=0.32,
            is_blinking=False,
            entity_type="person",
        )
        fid_ref = faces_q.upsert_face_detection(
            wconn,
            asset_id=ref_asset_id,
            bbox_x=0.28,
            bbox_y=0.22,
            bbox_w=0.34,
            bbox_h=0.42,
            landmarks_5pt=[[0.38, 0.32], [0.52, 0.32], [0.45, 0.43], [0.4, 0.52], [0.5, 0.52]],
            det_score=0.98,
            quality_score=0.95,
            embedding_f32=person_vec,
            eye_sharpness=180.0,
            ear_min=0.34,
            is_blinking=False,
            entity_type="person",
        )
        faces_q.assign_face(wconn, fid_target, person_id=person.id)
        faces_q.assign_face(wconn, fid_donor, person_id=person.id)
        faces_q.assign_face(wconn, fid_ref, person_id=person.id)

    transport = _LikenessCapturingTransport()

    # 1A. cloud_cleanup_nano with auto-selected likeness references
    with db.write_tx() as wconn:
        approval_cleanup = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_cleanup_nano",
                asset_ids=[target_id],
                instruction="Remove distracting pole behind head",
                attach_likeness_refs=True,
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    processed = run_worker_once(
        db,
        cfg,
        lanes=("cloud_optin",),
        cloud_transport=transport,
    )
    assert processed == 1
    assert len(transport.cleanup_calls) == 1
    call = transport.cleanup_calls[0]
    assert len(call["reference_images"]) >= 1
    assert "Identity-lock" in call["instruction"]

    # Verify 0-EXIF and 0-GPS on BOTH target proxy and attached likeness reference crop(s)
    _assert_zero_exif_and_gps(call["image"][0], tmp_path, "cleanup_target_upload.jpg")
    for idx, (ref_bytes, ref_mime) in enumerate(call["reference_images"]):
        assert ref_mime == "image/jpeg"
        _assert_zero_exif_and_gps(ref_bytes, tmp_path, f"cleanup_ref_{idx}.jpg")

    with db.read_conn() as rconn:
        variants = ec_q.list_asset_variants(rconn, target_id)
    assert len(variants) == 1
    assert variants[0].is_ai_generated is True
    assert fid_ref in variants[0].reference_face_ids
    assert variants[0].approval_id == approval_cleanup.approval_id

    # 1B. cloud_synthesize_best with explicit reference_face_ids
    with db.write_tx() as wconn:
        ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_synthesize_best",
                asset_ids=[target_id, donor_id],
                base_asset_id=target_id,
                instruction="Open eyes cleanly using donor frame",
                attach_likeness_refs=True,
                reference_face_ids=[fid_ref],
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    processed_synth = run_worker_once(
        db,
        cfg,
        lanes=("cloud_optin",),
        cloud_transport=transport,
    )
    assert processed_synth == 1
    assert len(transport.synthesis_calls) == 1
    sc = transport.synthesis_calls[0]
    assert len(sc["images"]) == 2
    assert len(sc["reference_images"]) == 1
    assert "Identity-lock" in sc["instruction"]
    _assert_zero_exif_and_gps(sc["reference_images"][0][0], tmp_path, "synth_ref_0.jpg")

    with db.read_conn() as rconn:
        synth_variants = [
            v for v in ec_q.list_asset_variants(rconn, target_id)
            if v.variant_type == "best_take_synthesis"
        ]
    assert len(synth_variants) == 1
    assert synth_variants[0].reference_face_ids == [fid_ref]
    assert synth_variants[0].is_ai_generated is True

    # 1C. cloud_edit_propose injects user's personal taste style_summary once >=3 edits exist
    with db.write_tx() as wconn:
        for aid in (target_id, donor_id, ref_asset_id):
            ec_q.save_edit_stack(
                wconn,
                aid,
                ParametricRecipe(contrast=10.0, highlights=-20.0, shadows=14.0, temp_shift=7.0),
            )
        app_propose = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_edit_propose",
                asset_ids=[target_id],
                instruction="Subtle editorial polish",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    execute_cloud_job(
        db,
        cfg,
        job_id=app_propose.job_id,
        job_type="cloud_edit_propose",
        approval_id=app_propose.approval_id,
        payload={"asset_ids": [target_id], "instruction": "Subtle editorial polish"},
        transport=transport,
        use_keyring=False,
    )
    assert len(transport.json_calls) == 1
    injected_prompt = transport.json_calls[0]["prompt"]
    assert "personal taste profile" in injected_prompt.lower()
    assert "highlight recovery" in injected_prompt.lower()

    # 1D. XMP AI Provenance (iptcExt:DigitalSourceType) when xmp_ai_provenance='true' vs 'false'
    shadow_xmp_on = write_shadow_xmp(db, cfg, target_id)
    xml_on = shadow_xmp_on.read_text(encoding="utf-8")
    assert IPTC_TRAINED_ALGORITHMIC_MEDIA in xml_on
    assert "iptcExt:DigitalSourceType" in xml_on

    # Verify with real exiftool that the emitted XMP is valid and exposes DigitalSourceType
    xmp_meta = _exiftool_json(shadow_xmp_on)
    digital_src_values = [
        str(v) for k, v in xmp_meta.items() if "digitalsourcetype" in k.lower()
    ]
    assert any("trainedAlgorithmicMedia" in v for v in digital_src_values), (
        f"Expected exiftool to parse iptcExt:DigitalSourceType, got: {xmp_meta}"
    )

    # Toggle xmp_ai_provenance='false' and verify tag is omitted cleanly
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"xmp_ai_provenance": "false"})
    export_res = export_xmp_assets(
        db,
        cfg,
        XmpExportRequest(
            asset_ids=[target_id],
            mode="sidecar_tree",
            output_dir=str(tmp_path / "xmp_off"),
        ),
    )
    assert export_res.exported_count == 1
    xml_off = Path(export_res.files[0]).read_text(encoding="utf-8")
    assert "DigitalSourceType" not in xml_off
    assert IPTC_TRAINED_ALGORITHMIC_MEDIA not in xml_off


# ---------------------------------------------------------------------------
# Test 2: T3.2 Pure-NumPy Personal Taste Profile & locked_sliders Preservation
# ---------------------------------------------------------------------------


def test_taste_profile_and_predict_personal_style_locked_sliders(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "taste_lib"

    # Bright Sony photos (2) + dark Fuji photo (1) + target bright Sony photo (1)
    _create_gps_jpeg(lib_root / "bright_1.jpg", size=(640, 480), color=(210, 200, 185), accent=(240, 230, 210))
    _create_gps_jpeg(lib_root / "bright_2.jpg", size=(640, 480), color=(205, 195, 180), accent=(235, 225, 205))
    _create_gps_jpeg(
        lib_root / "dark_fuji.jpg",
        size=(640, 480),
        color=(20, 25, 35),
        accent=(40, 45, 55),
        camera_make="FUJIFILM",
        camera_model="X100VI",
    )
    _create_gps_jpeg(lib_root / "target_bright.jpg", size=(640, 480), color=(212, 202, 188), accent=(242, 232, 212))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Taste", root_path=str(lib_root)))

    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        by_fn = {
            str(r["filename"]): int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
        }

    b1 = by_fn["bright_1.jpg"]
    b2 = by_fn["bright_2.jpg"]
    df = by_fn["dark_fuji.jpg"]
    tgt = by_fn["target_bright.jpg"]

    # Generate micro_320 proxies so 16-bin luminance histograms are computed from real proxies
    for aid in (b1, b2, df, tgt):
        generate_proxies_for_asset(db, cfg, aid, tiers=("micro_320",))

    # Populate camera metadata + visual embeddings
    bright_vec = _unit_vec(512, 7).tobytes()
    dark_vec = _unit_vec(512, 42).tobytes()
    with db.write_tx() as wconn:
        for aid, make, model, vec in (
            (b1, "Sony", "ILCE-7M4", bright_vec),
            (b2, "Sony", "ILCE-7M4", bright_vec),
            (df, "FUJIFILM", "X100VI", dark_vec),
            (tgt, "Sony", "ILCE-7M4", bright_vec),
        ):
            wconn.execute(
                """
                INSERT INTO asset_metadata (asset_id, camera_make, camera_model, raw_exif_json, extractor_version)
                VALUES (?, ?, ?, '{}', 'test_v1')
                ON CONFLICT(asset_id) DO UPDATE SET
                    camera_make = excluded.camera_make,
                    camera_model = excluded.camera_model
                """,
                (aid, make, model),
            )
            vs_q.upsert_image_embedding(
                wconn,
                asset_id=aid,
                model_id="Qdrant/clip-ViT-B-32-vision",
                vector_bytes=vec,
                captured_year=2025,
                library_id=lib.id,
            )

    # Fewer than 3 edits -> ready=False
    empty_profile = compute_taste_profile(db)
    assert empty_profile.edit_count == 0
    assert empty_profile.ready is False

    with db.write_tx() as wconn:
        ec_q.save_edit_stack(
            wconn,
            b1,
            ParametricRecipe(
                exposure_ev=-0.25,
                contrast=10.0,
                highlights=-22.0,
                shadows=12.0,
                temp_shift=6.0,
                lut_id="film_portra_subtle",
                lut_strength=0.45,
            ),
        )
        ec_q.save_edit_stack(
            wconn,
            b2,
            ParametricRecipe(
                exposure_ev=-0.15,
                contrast=8.0,
                highlights=-18.0,
                shadows=10.0,
                temp_shift=8.0,
                lut_id="film_portra_subtle",
                lut_strength=0.55,
            ),
        )

    two_profile = compute_taste_profile(db)
    assert two_profile.edit_count == 2
    assert two_profile.ready is False

    # Add 3rd edit (dark Fuji with very different recipe) -> ready=True
    with db.write_tx() as wconn:
        ec_q.save_edit_stack(
            wconn,
            df,
            ParametricRecipe(
                exposure_ev=0.80,
                contrast=-12.0,
                highlights=25.0,
                shadows=-20.0,
                temp_shift=-15.0,
                lut_id="film_classic_chrome",
                lut_strength=0.6,
            ),
        )

    profile = compute_taste_profile(db)
    assert profile.edit_count == 3
    assert profile.ready is True
    assert profile.median_recipe is not None
    assert profile.median_recipe.contrast == pytest.approx(8.0)
    assert profile.median_recipe.highlights == pytest.approx(-18.0)
    assert profile.top_luts[0]["lut_id"] == "film_portra_subtle"
    assert profile.top_luts[0]["count"] == 2
    assert "contrast" in profile.style_summary.lower()
    assert "highlight" in profile.style_summary.lower()

    # Predict style for target_bright with locked_sliders=["exposure_ev", "temp_shift"]
    current = ParametricRecipe(
        exposure_ev=0.42,
        temp_shift=-9.0,
        crop_x=0.1,
        crop_y=0.1,
        crop_w=0.8,
        crop_h=0.8,
    )
    t0 = time.perf_counter()
    pred = predict_personal_style(
        db,
        cfg,
        tgt,
        locked_sliders=["exposure_ev", "temp_shift"],
        current_recipe=current,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0  # pure NumPy <5ms core, generous CI ceiling for PIL micro proxy read

    assert pred.asset_id == tgt
    assert pred.confidence > 0.5
    # Closest neighbors must be b1 and b2 (matching embedding, bright luma hist, and Sony ILCE-7M4)
    assert set(pred.reference_asset_ids[:2]) == {b1, b2}
    # Unlocked sliders follow the bright Sony edits closely
    assert pred.recipe.contrast > 5.0
    assert pred.recipe.highlights < -10.0
    assert pred.recipe.lut_id == "film_portra_subtle"
    # Locked sliders strictly preserved verbatim from current_recipe!
    assert pred.recipe.exposure_ev == pytest.approx(0.42)
    assert pred.recipe.temp_shift == pytest.approx(-9.0)
    # Existing crop geometry preserved
    assert pred.recipe.crop_x == pytest.approx(0.1)
    assert pred.recipe.crop_w == pytest.approx(0.8)
    assert "locked slider" in pred.explanation.lower()

    # Verify locked_sliders with current_recipe=None preserves neutral 0.0
    pred_zero_lock = predict_personal_style(
        db,
        cfg,
        tgt,
        locked_sliders=["highlights", "contrast"],
        current_recipe=None,
    )
    assert pred_zero_lock.recipe.highlights == 0.0
    assert pred_zero_lock.recipe.contrast == 0.0


# ---------------------------------------------------------------------------
# Test 3: T3.3 Gated CPU Pets Re-ID & Strict Person/Pet Entity Isolation
# ---------------------------------------------------------------------------


class _FakePetEngine:
    model_id = "test/fake_pet_detector"

    def __init__(self, embedding: np.ndarray) -> None:
        self._embedding = embedding

    def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]:
        return [
            DetectedPet(
                bbox_x=0.22,
                bbox_y=0.18,
                bbox_w=0.50,
                bbox_h=0.55,
                det_score=0.91,
                species="dog",
                embedding_f32=self._embedding,
            )
        ]


def _make_mock_vlm_client(tags: list[str], subjects: list[str]) -> httpx.Client:
    analysis_payload = {
        "scene_summary": "A golden retriever sitting in a sunlit meadow.",
        "tags": tags,
        "subjects": subjects,
        "setting": "outdoor",
        "lighting": "daylight",
        "mood": ["cheerful"],
        "dominant_colors": ["gold", "green"],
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

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "qwen/qwen3.5-4b", "loaded": True}]},
            )
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json=[{"id": 0, "is_processing": False}])
        if request.url.path.endswith("/v1/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(analysis_payload)}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                },
            )
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(_handler))


def test_gated_pet_reid_vlm_trigger_and_entity_isolation(tmp_path: Path) -> None:
    # Keyword gating unit assertions
    assert is_pet_tag_list(["golden retriever", "park"]) is True
    assert is_pet_tag_list(["sleeping", "cat"]) is True
    assert is_pet_tag_list(["cute puppy"]) is True
    assert is_pet_tag_list(["tabby kitten"]) is True
    assert is_pet_tag_list(["family pet"]) is True
    assert is_pet_tag_list(["landscape", "hotdog", "caterpillar", "carpet", "portrait"]) is False

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "pets_lib"
    _create_gps_jpeg(lib_root / "dog_1.jpg", size=(640, 480), color=(90, 140, 80), accent=(215, 175, 95))
    _create_gps_jpeg(lib_root / "dog_2.jpg", size=(640, 480), color=(85, 135, 75), accent=(210, 170, 90))
    _create_gps_jpeg(lib_root / "mountain.jpg", size=(640, 480), color=(70, 100, 160), accent=(230, 235, 240))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Pets", root_path=str(lib_root)))

    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        by_fn = {
            str(r["filename"]): int(r["id"])
            for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
        }
    dog1_id = by_fn["dog_1.jpg"]
    dog2_id = by_fn["dog_2.jpg"]
    mtn_id = by_fn["mountain.jpg"]

    # 3A. VLM tagging enqueues pet_detect ONLY when pet tags appear AND pet_reid_enabled='true'
    with _make_mock_vlm_client(["dog", "golden retriever", "park"], ["dog"]) as pet_client:
        process_vlm_tag(db, cfg, dog1_id, http_client=pet_client)
    with _make_mock_vlm_client(["mountain", "alpine", "landscape"], ["mountain"]) as mtn_client:
        process_vlm_tag(db, cfg, mtn_id, http_client=mtn_client)

    with db.read_conn() as rconn:
        pet_jobs = rconn.execute(
            "SELECT asset_id, lane, job_type FROM jobs WHERE job_type = 'pet_detect'"
        ).fetchall()
    assert len(pet_jobs) == 1
    assert int(pet_jobs[0]["asset_id"]) == dog1_id
    assert str(pet_jobs[0]["lane"]) == "face_cpu"

    # Disable pet_reid_enabled and verify dog2 does NOT enqueue pet_detect
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"pet_reid_enabled": "false"})
    with _make_mock_vlm_client(["dog", "puppy", "yard"], ["puppy"]) as pet_client2:
        process_vlm_tag(db, cfg, dog2_id, http_client=pet_client2)

    with db.read_conn() as rconn:
        pet_jobs_after = rconn.execute(
            "SELECT asset_id FROM jobs WHERE job_type = 'pet_detect'"
        ).fetchall()
    assert [int(r["asset_id"]) for r in pet_jobs_after] == [dog1_id]

    # 3B. Strict isolation: create a HUMAN person with the exact same 512-d vector as our pet!
    shared_vec = _unit_vec(512, 19)
    with db.write_tx() as wconn:
        human = faces_q.create_person(wconn, "Alex Human", entity_type="person")
        human_fid = faces_q.upsert_face_detection(
            wconn,
            asset_id=mtn_id,
            bbox_x=0.4,
            bbox_y=0.2,
            bbox_w=0.2,
            bbox_h=0.25,
            landmarks_5pt=[[0.45, 0.28], [0.55, 0.28], [0.5, 0.34], [0.46, 0.4], [0.54, 0.4]],
            det_score=0.95,
            quality_score=0.90,
            embedding_f32=shared_vec.tobytes(),
            entity_type="person",
        )
        faces_q.assign_face(wconn, human_fid, person_id=human.id)

    # Execute queued pet_detect job for dog1 via worker queue (with injected PetEngine)
    fake_engine = _FakePetEngine(shared_vec)
    ran = run_worker_once(db, cfg, lanes=("face_cpu",), pet_engine=fake_engine, max_jobs=1)
    assert ran == 1

    # Also run process_pet_detect directly on dog2 using default salient crop + injected CLIP embedder
    res2 = process_pet_detect(
        db,
        cfg,
        dog2_id,
        image_embedder=lambda _crop_path: shared_vec,
        enqueue_downstream=True,
    )
    assert res2["detected_count"] == 1
    assert res2["faces"][0]["entity_type"] == "pet"
    assert res2["faces"][0]["person_id"] is None  # NEVER auto-assigned to human "Alex Human"!

    with db.read_conn() as rconn:
        dog1_faces = faces_q.list_asset_faces(rconn, dog1_id, entity_type="pet")
        dog1_people = faces_q.list_asset_faces(rconn, dog1_id, entity_type="person")
    assert len(dog1_faces) == 1
    assert len(dog1_people) == 0
    assert dog1_faces[0].person_id is None  # Strictly isolated from human with identical vector!

    # Verify 160x160 pet WebP crop was written on disk
    crop_path = cfg.cache_dir / f"faces/{dog1_faces[0].id % 256:02x}/{dog1_faces[0].id}.webp"
    assert crop_path.is_file()
    with Image.open(crop_path) as cim:
        assert cim.size == (160, 160)

    # Run face clustering -> pet detections cluster strictly as entity_type='pet' without human suggestions
    cluster_res = run_face_clustering(db)
    assert cluster_res["clusters_created"] == 1
    with db.read_conn() as rconn:
        pet_overview = faces_q.list_people_overview(rconn, entity_type="pet")
        person_overview = faces_q.list_people_overview(rconn, entity_type="person")
    assert len(pet_overview.clusters) == 1
    assert pet_overview.clusters[0].entity_type == "pet"
    assert pet_overview.clusters[0].face_count == 2
    assert pet_overview.clusters[0].suggested_person_id is None  # Never suggests human!
    assert len(person_overview.clusters) == 0


# ---------------------------------------------------------------------------
# Test 4: T3.4 Syncthing Temp Skip & Inbox settle_seconds Guard
# ---------------------------------------------------------------------------


def test_syncthing_temp_files_and_inbox_settle_seconds(tmp_path: Path) -> None:
    assert is_sync_temp_filename(".syncthing.IMG_001.jpg.tmp") is True
    assert is_sync_temp_filename("IMG_002.jpg.syncthing.tmp") is True
    assert is_sync_temp_filename("IMG_003.jpg.part") is True
    assert is_sync_temp_filename("IMG_004.jpg.crdownload") is True
    assert is_sync_temp_filename("upload.tmp") is True
    assert is_sync_temp_filename("IMG_005.jpg") is False

    db, _cfg = _make_env(tmp_path)
    inbox_root = tmp_path / "syncthing_inbox"
    inbox_root.mkdir(parents=True)

    # Syncthing & partial sync temp files (all must be ignored)
    for bad_name in (
        ".syncthing.IMG_001.jpg.tmp",
        "IMG_002.jpg.syncthing.tmp",
        "IMG_003.jpg.part",
        "IMG_004.jpg.crdownload",
        "IMG_005.tmp",
    ):
        _create_gps_jpeg(inbox_root / bad_name, size=(320, 240))

    # One settled JPEG (mtime 30s ago) and one fresh JPEG (mtime = now)
    settled_jpg = _create_gps_jpeg(inbox_root / "settled_photo.jpg", size=(640, 480))
    fresh_jpg = _create_gps_jpeg(inbox_root / "fresh_upload.jpg", size=(640, 480))

    now_s = time.time()
    os.utime(settled_jpg, (now_s - 30.0, now_s - 30.0))
    os.utime(fresh_jpg, (now_s, now_s))

    with db.write_tx() as wconn:
        inbox_lib = libs_q.create_library(
            wconn,
            LibraryCreate(
                name="Phone Inbox",
                root_path=str(inbox_root),
                is_inbox=True,
                settle_seconds=10,
            ),
        )

    summary = reconcile_library(db, inbox_lib.id, enqueue_downstream=False)
    assert summary.files_scanned == 1
    assert summary.files_added == 1

    with db.read_conn() as rconn:
        ingested = [
            str(r["filename"])
            for r in rconn.execute("SELECT filename FROM assets WHERE library_id = ?", (inbox_lib.id,)).fetchall()
        ]
    assert ingested == ["settled_photo.jpg"]

    # Direct ingest_single_path must ALSO skip fresh_upload.jpg while settling
    skipped_id = ingest_single_path(db, inbox_lib.id, fresh_jpg, enqueue_downstream=False)
    assert skipped_id is None

    # Age fresh_upload.jpg past settle_seconds -> now ingests cleanly
    os.utime(fresh_jpg, (now_s - 20.0, now_s - 20.0))
    ingested_id = ingest_single_path(db, inbox_lib.id, fresh_jpg, enqueue_downstream=False)
    assert ingested_id is not None


# ---------------------------------------------------------------------------
# Test 5: T3.4 Unencrypted & Password-Encrypted AES-256-GCM Static Web Gallery
# ---------------------------------------------------------------------------


def test_static_web_gallery_unencrypted_and_aes256_gcm_encrypted(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "gallery_originals"
    p1 = _create_gps_jpeg(lib_root / "sunset_01.jpg", size=(1600, 1200), color=(210, 120, 75))
    p2 = _create_gps_jpeg(lib_root / "harbor_02.jpg", size=(1400, 1050), color=(45, 95, 155))

    orig_hashes = {p1: _sha256_file(p1), p2: _sha256_file(p2)}

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="Trips", root_path=str(lib_root)))

    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        aids = [
            int(r["id"])
            for r in rconn.execute("SELECT id FROM assets ORDER BY filename ASC").fetchall()
        ]
    assert len(aids) == 2

    secret_caption_1 = "TopSecret Alpine Sunset Caption 99123"
    secret_caption_2 = "Confidential Harbor Dusk Note 77451"
    with db.write_tx() as wconn:
        assets_q.update_asset(wconn, aids[0], AssetUpdateRequest(user_caption=secret_caption_1))
        assets_q.update_asset(wconn, aids[1], AssetUpdateRequest(user_caption=secret_caption_2))
        col = col_q.create_collection(
            wconn,
            CollectionCreate(name="Private Trip Album", description="Secret Family Memories"),
        )
        col_q.add_collection_items(wconn, col.id, aids)

    # Lock source library strictly read-only (chmod -R a-w) during BOTH exports!
    _chmod_tree(lib_root, writable=False)
    try:
        # 5A. Unencrypted static gallery export
        plain_out = tmp_path / "exports" / "plain_gallery"
        plain_res = export_static_web_gallery(
            db,
            cfg,
            col.id,
            StaticGalleryExportRequest(
                title="Public Alpine Showcase",
                subtitle="Summer 2025",
                output_dir=str(plain_out),
                max_long_edge=1024,
                include_captions=True,
                include_dates=True,
            ),
        )
        assert plain_res.encrypted is False
        assert plain_res.asset_count == 2
        assert plain_res.total_bytes > 0
        plain_index = Path(plain_res.index_html_path)
        assert plain_index.is_file()
        html_plain = plain_index.read_text(encoding="utf-8")
        assert "Public Alpine Showcase" in html_plain
        assert secret_caption_1 in html_plain
        # Zero external CDN URLs
        assert "http://" not in html_plain
        assert "https://" not in html_plain

        img1_path = plain_out / "images" / "0001.webp"
        thumb1_path = plain_out / "thumbs" / "0001.webp"
        assert img1_path.is_file() and thumb1_path.is_file()
        with Image.open(img1_path) as im_out:
            assert max(im_out.size) <= 1024
        # Verify exported WebP has 0 EXIF & 0 GPS via real exiftool
        meta_out = _exiftool_json(img1_path)
        for k in meta_out:
            low = k.lower()
            if low.startswith("exiftool:"):
                continue
            assert not low.startswith(("exif", "ifd0:", "ifd1:")), f"EXIF leaked in gallery export: {k}"
            assert "gps" not in low, f"GPS leaked in gallery export: {k}"

        # 5B. Password-encrypted AES-256-GCM static gallery export
        enc_out = tmp_path / "exports" / "encrypted_gallery"
        pw = "CorrectHorseBatteryStaple!42"
        enc_res = export_static_web_gallery(
            db,
            cfg,
            col.id,
            StaticGalleryExportRequest(
                title="Secret Title 8811",
                subtitle="Secret Subtitle 8822",
                output_dir=str(enc_out),
                password=pw,
                max_long_edge=960,
                include_captions=True,
                include_dates=True,
            ),
        )
        assert enc_res.encrypted is True
        assert enc_res.asset_count == 2
        assert enc_res.total_bytes > 0

        # ZERO plaintext .webp files anywhere in encrypted output directory!
        # V5 encrypted galleries store lightweight index.html + manifest.enc + per-photo binary .webp.enc files
        all_enc_files = sorted(p.relative_to(enc_out).as_posix() for p in enc_out.rglob("*") if p.is_file())
        assert not any(f.endswith(".webp") for f in all_enc_files), f"Plaintext WebP leaked: {all_enc_files}"
        assert all_enc_files == [
            "images/0001.webp.enc",
            "images/0002.webp.enc",
            "index.html",
            "manifest.enc",
            "thumbs/0001.webp.enc",
            "thumbs/0002.webp.enc",
        ]

        enc_index = Path(enc_res.index_html_path)
        raw_enc_bytes = enc_index.read_bytes()
        html_enc = raw_enc_bytes.decode("utf-8")

        # Zero external CDN requests & native lazy WebCrypto unlock (IntersectionObserver + Blob URLs)
        assert "http://" not in html_enc
        assert "https://" not in html_enc
        assert "crypto.subtle" in html_enc
        assert "PBKDF2" in html_enc
        assert "AES-GCM" in html_enc
        assert "IntersectionObserver" in html_enc
        assert "createObjectURL" in html_enc
        assert "ENCRYPTED_GALLERY_CONFIG" in html_enc

        # ZERO plaintext captions, titles, subtitles, or WebP magic/base64 bytes on disk!
        manifest_raw_text = (enc_out / "manifest.enc").read_text(encoding="utf-8")
        for blob_text in (html_enc, manifest_raw_text):
            for forbidden in (
                secret_caption_1,
                secret_caption_2,
                "Secret Title 8811",
                "Secret Subtitle 8822",
                "Private Trip Album",
                "RIFF",
                "UklGR",  # base64 prefix of "RIFF" WebP header
            ):
                assert forbidden not in blob_text, f"Plaintext leak found in encrypted bundle: {forbidden!r}"

        # Parse manifest.enc envelope and verify real PBKDF2 (200k) + AES-256-GCM decryption
        envelope = json.loads(manifest_raw_text)
        assert envelope["v"] == 2
        assert envelope["kdf"] == "PBKDF2-SHA256"
        assert envelope["iterations"] == PBKDF2_ITERATIONS == 200_000
        assert envelope["cipher"] == "AES-256-GCM"

        # Wrong password must fail GCM authentication
        with pytest.raises(InvalidTag):
            decrypt_gallery_envelope(envelope, "WrongPassword!")

        # Correct password decrypts lightweight manifest with captions & per-photo .webp.enc pointers
        decrypted = decrypt_gallery_envelope(envelope, pw)
        assert decrypted["title"] == "Secret Title 8811"
        assert decrypted["subtitle"] == "Secret Subtitle 8822"
        assert len(decrypted["items"]) == 2
        assert {it["caption"] for it in decrypted["items"]} == {secret_caption_1, secret_caption_2}

        # Decrypt per-photo binary .webp.enc payload using derived PBKDF2 key
        salt = base64.b64decode(envelope["salt_b64"])
        aes_key = derive_gallery_key(pw, salt, envelope["iterations"])
        img_enc_bytes = (enc_out / decrypted["items"][0]["image_enc"]).read_bytes()
        assert b"RIFF" not in img_enc_bytes[:16]
        dec_webp = decrypt_gallery_binary(img_enc_bytes, aes_key)
        assert dec_webp[:4] == b"RIFF" and dec_webp[8:12] == b"WEBP"
        with Image.open(io.BytesIO(dec_webp)) as dim:
            assert max(dim.size) <= 960
    finally:
        _chmod_tree(lib_root, writable=True)

    # Originals strictly untouched
    for path, expected_hash in orig_hashes.items():
        assert _sha256_file(path) == expected_hash
