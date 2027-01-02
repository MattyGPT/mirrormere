"""Comprehensive Phase 1 tests for 32-bit Linear Darkroom, RAW AI Denoise, Auto-Horizon,
3D LUT GPU Textures / Reference Look Transfer, Unified Exporters, Delta Taste & Batch Develop API.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
import rawpy
from fastapi.testclient import TestClient
from PIL import Image, ImageCms

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.imaging.horizon import MAX_HORIZON_ANGLE_DEG, detect_horizon_angle
from mirrormere.imaging.linear_pipeline import (
    apply_linear_pipeline,
    bradford_wb_matrix,
    decode_image_linear_f32,
    guided_filter_gray,
)
from mirrormere.imaging.raw_denoise import (
    CLIPPED_RADIUS,
    DenoiseModelSpec,
    blend_denoised_luminance,
    camera_raw_amount_curve,
    denoise_bayer_bm3d,
    denoise_rgb_bm3d,
    discover_denoise_models,
    export_linear_dng,
    match_midtone_gain,
    pack_bayer_rggb,
    protect_clipped_highlights,
    run_raw_ai_denoise,
    run_tiled_onnx_denoise,
)
from mirrormere.models import (
    BookExportRequest,
    CollectionCreate,
    ColorGradingWheels,
    ColorWheelGrade,
    HslAdjustments,
    HslChannelAdjustment,
    LibraryCreate,
    ParametricRecipe,
    PhotoBookCreateRequest,
    RenderVersionRequest,
    SlotAssignRequest,
    SpotHealStroke,
    StaticGalleryExportRequest,
    ToneCurveParametric,
)
from mirrormere.worker.handlers.book_exporter import export_photo_book
from mirrormere.worker.handlers.edit_renderer import (
    apply_parametric_recipe_fullres,
    render_and_save_version,
)
from mirrormere.worker.handlers.gallery_exporter import (
    decrypt_gallery_binary,
    decrypt_gallery_envelope,
    derive_gallery_key,
    export_static_web_gallery,
)
from mirrormere.worker.handlers.luts import (
    apply_lut_to_rgb,
    build_reference_match_lut,
    export_lut_texture_rgb8,
    save_custom_lut,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.taste_profile import predict_personal_style


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return db, cfg


def _exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool must be installed"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", "-n", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = json.loads(proc.stdout)
    assert isinstance(rows, list) and rows
    return dict(rows[0])


def _make_rgb_jpeg(
    path: Path,
    arr: np.ndarray,
    *,
    exif_make: str | None = None,
    exif_model: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="JPEG", quality=94)
    if exif_make or exif_model:
        exiftool = shutil.which("exiftool")
        assert exiftool is not None
        cmd = [exiftool, "-overwrite_original"]
        if exif_make:
            cmd.append(f"-Make={exif_make}")
        if exif_model:
            cmd.append(f"-Model={exif_model}")
        cmd.extend(
            [
                "-DateTimeOriginal=2026:03:15 14:20:00",
                "-GPSLatitude=47.3769",
                "-GPSLatitudeRef=N",
                "-GPSLongitude=8.5417",
                "-GPSLongitudeRef=E",
                str(path),
            ]
        )
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    return path


def _make_synthetic_bayer_mosaic(
    rgb_clean: np.ndarray,
    pattern: np.ndarray,
    *,
    black: float = 512.0,
    white: float = 16383.0,
    noise_std: float = 0.0,
    seed: int = 42,
) -> np.ndarray:
    """Sample an RGB float32 [0, 1+] image onto a 2x2 Bayer CFA sensor mosaic."""
    h, w = rgb_clean.shape[:2]
    mosaic = np.zeros((h, w), dtype=np.float32)
    # 0=R, 1=G1, 2=B, 3=G2
    ch_map = {0: 0, 1: 1, 2: 2, 3: 1}
    for dy in range(2):
        for dx in range(2):
            c = ch_map[int(pattern[dy, dx])]
            mosaic[dy::2, dx::2] = rgb_clean[dy::2, dx::2, c]
    if noise_std > 0.0:
        rng = np.random.default_rng(seed)
        mosaic = mosaic + rng.normal(0.0, noise_std, size=mosaic.shape).astype(np.float32)
    raw = black + mosaic * (white - black)
    return np.clip(raw, 0.0, white * 1.2).astype(np.float32)


def _psnr(ref: np.ndarray, est: np.ndarray) -> float:
    mse = float(np.mean(np.square(ref.astype(np.float64) - est.astype(np.float64))))
    if mse <= 1e-12:
        return 99.0
    return float(10.0 * np.log10(1.0 / mse))


# ============================================================================
# 1. Canonical 32-Bit Linear Darkroom Pipeline & ICC Profile Fix
# ============================================================================


def test_linear_pipeline_raw_highlight_headroom_guided_filter_and_bradford_wb() -> None:
    """Verify >1.0 RAW highlight recovery, halo-free guided filter, and Bradford LMS WB."""
    # 1. Scene-referred linear image with >1.0 RAW highlight headroom ([0.4, 1.4, 2.6])
    hdr = np.zeros((64, 96, 3), dtype=np.float32)
    hdr[:, :32, :] = 0.25  # midtone
    hdr[:, 32:64, :] = 1.45  # +0.5 EV above clip
    hdr[:, 64:, :] = 2.80  # +1.5 EV above clip

    # Pulling highlights=-90 in continuous linear space recovers clear tonal separation above 1.0!
    rec_hi = apply_linear_pipeline(hdr, ParametricRecipe(highlights=-90.0))
    mid_v = int(rec_hi[32, 16, 0])
    hi1_v = int(rec_hi[32, 48, 0])
    hi2_v = int(rec_hi[32, 80, 0])
    assert mid_v < hi1_v < hi2_v < 255  # Strictly separated, NOT hard-clipped to 255!

    # Exposure -1.5 EV pulls 2.80 -> 0.99 linear, completely recovering both bright bands
    rec_ev = apply_linear_pipeline(hdr, ParametricRecipe(exposure_ev=-1.5))
    assert int(rec_ev[32, 48, 0]) < int(rec_ev[32, 80, 0])
    assert int(rec_ev[32, 48, 0]) < 215

    # 2. Guided filter edge-preservation (zero halo across sharp step edge)
    step = np.zeros((96, 96), dtype=np.float32)
    step[:, 48:] = 1.0
    gf = guided_filter_gray(step, step, radius=12, eps=0.01)
    assert float(gf[48, 40]) < 0.05  # Dark side stays clean, no bright halo bleed
    assert float(gf[48, 56]) > 0.95  # Bright side stays clean, no dark halo bleed

    # Highlights/shadows recovery on sharp step edge produces zero dark halo overshoot on bright side
    step_rgb = np.zeros((96, 96, 3), dtype=np.float32)
    step_rgb[:, :48, :] = 0.04
    step_rgb[:, 48:, :] = 0.78
    hs_out = apply_linear_pipeline(step_rgb, ParametricRecipe(shadows=65.0, highlights=-45.0))
    # Bright pixels near edge (col 50) should closely match far interior (col 88) — no dark halo!
    edge_bright = float(hs_out[48, 50, 0])
    far_bright = float(hs_out[48, 88, 0])
    assert abs(edge_bright - far_bright) < 12.0

    # 3. Bradford LMS White Balance chromatic adaptation
    ident = bradford_wb_matrix()
    assert np.allclose(ident, np.eye(3, dtype=np.float32), atol=1e-6)

    gray_lin = np.full((16, 16, 3), 0.25, dtype=np.float32)
    warm_u8 = apply_linear_pipeline(gray_lin, ParametricRecipe(temp_shift=45.0))
    cool_u8 = apply_linear_pipeline(gray_lin, ParametricRecipe(temp_shift=-45.0))
    mag_u8 = apply_linear_pipeline(gray_lin, ParametricRecipe(tint=45.0))
    grn_u8 = apply_linear_pipeline(gray_lin, ParametricRecipe(tint=-45.0))
    assert int(warm_u8[8, 8, 0]) > int(warm_u8[8, 8, 2]) + 15
    assert int(cool_u8[8, 8, 2]) > int(cool_u8[8, 8, 0]) + 15
    assert int(mag_u8[8, 8, 0]) > int(mag_u8[8, 8, 1]) + 5
    assert int(grn_u8[8, 8, 1]) > int(grn_u8[8, 8, 0]) + 5


def test_linear_pipeline_all_v5_extended_controls_and_16bit_tiff_decode(tmp_path: Path) -> None:
    """Verify tone curve, 8-ch HSL, 3-way color grading, dehaze, texture, shadow-tapered sharpen,
    defringe, vignette, grain, spot-heal/clone, and 16-bit TIFF linear decode."""
    # 1. Shadow-tapered Unsharp Mask Sharpening: sharpens midtone edge WITHOUT amplifying deep shadow noise!
    rng = np.random.default_rng(77)
    scene = np.full((128, 128, 3), 0.0008, dtype=np.float32)  # Deep shadow (~0.01 sRGB)
    # Add high-ISO noise in deep shadow top half
    scene[:64, :, :] = np.clip(
        scene[:64, :, :] + rng.normal(0.0, 0.0004, size=(64, 128, 3)).astype(np.float32),
        0.0,
        0.002,
    )
    # Sharp midtone vertical edge in bottom half
    scene[64:, :64, :] = 0.16
    scene[64:, 64:, :] = 0.36
    base_u8 = apply_linear_pipeline(scene, ParametricRecipe())
    sharp_u8 = apply_linear_pipeline(
        scene,
        ParametricRecipe(sharpen_amount=120.0, sharpen_radius=1.2, sharpen_detail=50.0, sharpen_masking=10.0),
    )
    # Deep shadow top half must be virtually untouched (shadow taper suppresses noise amplification!)
    shadow_diff = float(np.mean(np.abs(sharp_u8[:56].astype(np.float32) - base_u8[:56].astype(np.float32))))
    assert shadow_diff < 0.2
    # Midtone edge in bottom half must gain crisp local edge contrast!
    base_edge_jump = float(base_u8[96, 65, 0]) - float(base_u8[96, 62, 0])
    sharp_edge_jump = float(sharp_u8[96, 65, 0]) - float(sharp_u8[96, 62, 0])
    assert sharp_edge_jump > base_edge_jump + 8.0

    # 2. 8-channel HSL Color Mixer: desaturate green without altering pure red
    color_blocks = np.zeros((32, 64, 3), dtype=np.uint8)
    color_blocks[:, :32] = [210, 40, 40]  # red
    color_blocks[:, 32:] = [40, 195, 55]  # green
    hsl_out = apply_parametric_recipe_fullres(
        color_blocks,
        ParametricRecipe(hsl_adjustments=HslAdjustments(green=HslChannelAdjustment(saturation=-90.0))),
    )
    # Red block remains strongly red; green block loses saturation dramatically
    assert int(hsl_out[16, 16, 0]) - int(hsl_out[16, 16, 1]) > 140
    assert abs(int(hsl_out[16, 48, 1]) - int(hsl_out[16, 48, 0])) < 35

    # 3. 3-way Color Grading Wheels + Parametric/Point Tone Curve + Vignette + Film Grain + Dehaze + Texture
    grad = np.linspace(25, 225, 96, dtype=np.uint8)
    ramp = np.repeat(grad[None, :, None], 96, axis=0)
    ramp_rgb = np.repeat(ramp, 3, axis=2)
    graded = apply_parametric_recipe_fullres(
        ramp_rgb,
        ParametricRecipe(
            tone_curve=ToneCurveParametric(
                shadows=20.0,
                highlights=-15.0,
                rgb_points=[(0.0, 0.02), (0.5, 0.56), (1.0, 0.98)],
            ),
            color_grading=ColorGradingWheels(
                shadows=ColorWheelGrade(hue=230.0, saturation=50.0, luminance=0.0),
                highlights=ColorWheelGrade(hue=40.0, saturation=45.0, luminance=0.0),
            ),
            dehaze=25.0,
            texture=25.0,
            vignette_amount=-55.0,
            grain_amount=30.0,
        ),
    )
    assert graded.shape == ramp_rgb.shape and graded.dtype == np.uint8
    # Shadows tinted cool blue, highlights tinted warm amber, corners darkened by vignette
    assert int(graded[48, 12, 2]) > int(graded[48, 12, 0])
    assert int(graded[48, 84, 0]) > int(graded[48, 84, 2])
    assert float(graded[2, 2].mean()) < float(graded[48, 48].mean())

    # 4. Chromatic Aberration Defringe reduces purple fringe along bright/dark edge
    fringe_img = np.zeros((64, 64, 3), dtype=np.uint8)
    fringe_img[:, :31] = [20, 20, 20]
    fringe_img[:, 31:33] = [210, 40, 215]  # Purple CA fringe right on edge
    fringe_img[:, 33:] = [245, 245, 245]
    defringed = apply_parametric_recipe_fullres(fringe_img, ParametricRecipe(defringe=90.0))
    orig_purple = min(int(fringe_img[32, 31, 0]), int(fringe_img[32, 31, 2])) - int(fringe_img[32, 31, 1])
    new_purple = min(int(defringed[32, 31, 0]), int(defringed[32, 31, 2])) - int(defringed[32, 31, 1])
    assert new_purple < orig_purple * 0.45

    # 5. Spot-Heal (OpenCV Telea) removes dust spot cleanly
    sky = np.full((80, 80, 3), [110, 165, 220], dtype=np.uint8)
    cv2.circle(sky, (40, 40), 4, (15, 15, 15), -1)  # Dark sensor dust spot
    healed = apply_parametric_recipe_fullres(
        sky,
        ParametricRecipe(spot_heals=[SpotHealStroke(x=0.5, y=0.5, radius=0.08, mode="heal")]),
    )
    assert float(healed[40, 40].mean()) > 140.0

    # 6. 16-bit TIFF decode preserves >8-bit precision (never prematurely quantized to uint8!)
    ramp16 = np.zeros((16, 256, 3), dtype=np.uint16)
    vals16 = np.linspace(10000, 10255, 256, dtype=np.uint16)  # 1-unit 16-bit steps (<1 8-bit step!)
    ramp16[:, :, 0] = vals16[None, :]
    ramp16[:, :, 1] = vals16[None, :]
    ramp16[:, :, 2] = vals16[None, :]
    tiff_path = tmp_path / "grad16.tif"
    v16 = pyvips.Image.new_from_memory(ramp16.tobytes(), 256, 16, 3, "ushort").copy(interpretation="rgb16")
    v16.tiffsave(str(tiff_path))
    lin16 = decode_image_linear_f32(tiff_path, is_raw=False)
    assert lin16.dtype == np.float32
    # Must contain > 10 distinct values across a 256-unit 16-bit span (8-bit would collapse to <=2!)
    assert len(np.unique(np.round(lin16[8, :, 0], 6))) > 10


def test_edit_renderer_fixes_wide_gamut_icc_profile_export_corruption(tmp_path: Path) -> None:
    """Display P3 / non-sRGB originals converted to sRGB must NEVER inherit the old ICC profile."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "icc_lib"
    img_path = _make_rgb_jpeg(
        lib_root / "wide_gamut.jpg",
        np.full((120, 160, 3), [210, 90, 60], dtype=np.uint8),
        exif_make="Apple",
        exif_model="iPhone 16 Pro",
    )

    # Inject a non-sRGB ICC profile (custom description 'P3WD') into the original
    lab_icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    # LittleCMS v4 stores mluc ProfileDescription in UTF-16BE
    custom_icc = lab_icc.replace("sRGB".encode("utf-16-be"), "P3WD".encode("utf-16-be"))
    assert "P3WD".encode("utf-16-be") in custom_icc
    tmp_icc = tmp_path / "fake_p3.icc"
    tmp_icc.write_bytes(custom_icc)
    exiftool = shutil.which("exiftool")
    assert exiftool is not None
    subprocess.run(
        [exiftool, "-overwrite_original", f"-ICC_Profile<={tmp_icc}", str(img_path)],
        check=True,
        capture_output=True,
    )
    orig_tags = _exiftool_json(img_path)
    assert "P3WD" in str(orig_tags.get("ICC_Profile:ProfileDescription", ""))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="ICCLib", root_path=str(lib_root)))
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])

    with db.write_tx() as wconn:
        edits_q.save_edit_stack(wconn, aid, ParametricRecipe(exposure_ev=0.25, contrast=10.0))

    res = render_and_save_version(
        db,
        cfg,
        aid,
        RenderVersionRequest(destination="managed_variant", format="jpeg", quality=95),
    )
    out_path = Path(res.saved_path)
    out_tags = _exiftool_json(out_path)
    assert out_tags.get("IFD0:Make") == "Apple"
    assert out_tags.get("IFD0:Model") == "iPhone 16 Pro"
    assert "Mirrormere" in str(out_tags.get("IFD0:Software", ""))
    # Critical ICC fix assertion: original P3WD profile MUST NOT leak; true sRGB ICC must be embedded!
    desc = str(out_tags.get("ICC_Profile:ProfileDescription", ""))
    assert "P3WD" not in desc
    assert "srgb" in desc.lower()
    assert int(out_tags.get("ExifIFD:ColorSpace", 0)) == 1


# ============================================================================
# 2. DxO DeepPRIME-Class RAW AI Denoise Engine & Linear DNG Export
# ============================================================================


@pytest.mark.parametrize(
    "pattern",
    [
        np.array([[0, 1], [3, 2]], dtype=np.int32),  # RGGB
        np.array([[2, 3], [1, 0]], dtype=np.int32),  # BGGR
        np.array([[1, 0], [2, 3]], dtype=np.int32),  # GRBG
        np.array([[3, 2], [0, 1]], dtype=np.int32),  # GBRG
    ],
)
def test_pack_bayer_rggb_all_four_phases_and_odd_dimensions(pattern: np.ndarray) -> None:
    """Verify PackedBayer aligns RGGB/BGGR/GRBG/GBRG and odd dimensions cleanly with zero phase shift."""
    # Distinct flat RGB values: R=0.80, G=0.50, B=0.20
    clean = np.zeros((35, 47, 3), dtype=np.float32)
    clean[..., 0] = 0.80
    clean[..., 1] = 0.50
    clean[..., 2] = 0.20

    mosaic = _make_synthetic_bayer_mosaic(clean, pattern, black=256.0, white=4095.0)
    packed = pack_bayer_rggb(mosaic, pattern, black_level=256.0, white_level=4095.0)

    assert packed.tensor.ndim == 4
    assert packed.tensor.shape[0] == 1 and packed.tensor.shape[1] == 4
    assert packed.orig_h == 35 and packed.orig_w == 47

    # Canonical plane order MUST always be [R=0.80, G1=0.50, G2=0.50, B=0.20] regardless of Bayer phase!
    assert float(np.median(packed.tensor[0, 0])) == pytest.approx(0.80, abs=1e-3)
    assert float(np.median(packed.tensor[0, 1])) == pytest.approx(0.50, abs=1e-3)
    assert float(np.median(packed.tensor[0, 2])) == pytest.approx(0.50, abs=1e-3)
    assert float(np.median(packed.tensor[0, 3])) == pytest.approx(0.20, abs=1e-3)


def test_tiled_onnx_denoise_gain_match_clip_protect_bm3d_and_amount_blend(tmp_path: Path) -> None:
    """Test tiled Hann ONNX blending, 1-scalar midtone gain match, CLIPPED_RADIUS=8 protection,
    zero-download BM3D on noisy synthetic Bayer mosaic, and Camera Raw 18.7 luminance-only blending."""
    # 1. Tiled ONNX Hann/cosine feathering produces seam-free exact reconstruction
    h_half, w_half = 80, 96
    yy = np.linspace(0.1, 0.7, h_half, dtype=np.float32)[:, None]
    xx = np.linspace(0.2, 0.8, w_half, dtype=np.float32)[None, :]
    rggb_in = np.stack(
        [xx * np.ones_like(yy), 0.5 * (xx + yy), 0.5 * (xx + yy), yy * np.ones_like(xx)],
        axis=0,
    )[None, ...]

    tile_calls: list[tuple[int, int]] = []

    def _mock_bayer_session(_spec: DenoiseModelSpec, _dev: str) -> tuple[Any, str]:
        def _runner(tile: np.ndarray) -> np.ndarray:
            tile_calls.append((int(tile.shape[2]), int(tile.shape[3])))
            # Upsample 4ch RGGB -> 3ch full-res RGB [1, 3, 2*H, 2*W]
            r = np.repeat(np.repeat(tile[0, 0], 2, axis=0), 2, axis=1)
            g = np.repeat(np.repeat(0.5 * (tile[0, 1] + tile[0, 2]), 2, axis=0), 2, axis=1)
            b = np.repeat(np.repeat(tile[0, 3], 2, axis=0), 2, axis=1)
            return np.stack([r, g, b], axis=0)[None, ...].astype(np.float32)

        return _runner, "cpu"

    spec = DenoiseModelSpec(
        model_id="rawnind_utnet2_bayer",
        name="Mock UtNet2",
        cfa_type="bayer",
        input_layout="rggb_4ch",
        scale=2,
        tile_size=48,
        overlap=16,
    )
    merged, prov = run_tiled_onnx_denoise(
        rggb_in,
        spec,
        device="cpu",
        session_factory=_mock_bayer_session,
    )
    assert prov == "cpu"
    assert len(tile_calls) >= 4  # Actually exercised multi-tile overlapping stitching!
    assert merged.shape == (h_half * 2, w_half * 2, 3)
    # Compare against single-shot full output -> seam blending must be exact (<1e-5)!
    expected_r = np.repeat(np.repeat(rggb_in[0, 0], 2, axis=0), 2, axis=1)
    assert float(np.max(np.abs(merged[..., 0] - expected_r))) < 1e-5

    # 2. 1-Scalar midtone gain matching + deep-shadow offset guard
    ref_lin = np.zeros((64, 64, 3), dtype=np.float32)
    ref_lin[:32, :, :] = 0.005  # deep shadow
    ref_lin[32:, :, :] = 0.40  # midtone
    drifted = ref_lin * np.float32(0.75)
    drifted[:32, :, :] += np.float32(0.025)  # neural dark gray pedestal
    aligned, gain = match_midtone_gain(drifted, ref_lin)
    assert gain == pytest.approx(1.0 / 0.75, rel=0.02)
    assert float(np.median(aligned[40:, :, 1])) == pytest.approx(0.40, abs=0.01)
    assert float(np.median(aligned[:24, :, 1])) < 0.015  # Pedestal removed!

    # 3. CLIPPED_RADIUS=8 clipped-highlight feathering replaces neural magenta artifacts with analytical white
    assert CLIPPED_RADIUS == 8
    ref_clip = np.full((64, 64, 3), 0.35, dtype=np.float32)
    ref_clip[28:36, 28:36, :] = 1.0  # Blown sun core
    bad_den = ref_clip.copy()
    bad_den[26:38, 26:38, :] = [1.0, 0.2, 0.9]  # Magenta neural hallucination around clipped sun
    protected = protect_clipped_highlights(bad_den, ref_clip, radius=CLIPPED_RADIUS)
    # Clipped core restored to clean white [1, 1, 1], far midtone stays untouched
    assert float(protected[32, 32, 1]) > 0.95
    assert float(protected[4, 4, 1]) == pytest.approx(0.35, abs=1e-4)

    # 4. Zero-download builtin_bm3d on noisy high-ISO synthetic Bayer CFA mosaic & linear RGB
    clean = np.zeros((96, 96, 3), dtype=np.float32)
    clean[:48, :, :] = [0.22, 0.34, 0.56]  # blue sky
    clean[48:, :48, :] = [0.48, 0.32, 0.22]  # warm wall
    clean[48:, 48:, :] = [0.24, 0.44, 0.26]  # green foliage
    bayer_pat = np.array([[0, 1], [3, 2]], dtype=np.int32)
    noisy_mosaic = _make_synthetic_bayer_mosaic(clean, bayer_pat, black=512.0, white=16383.0, noise_std=0.065, seed=11)
    packed_noisy = pack_bayer_rggb(noisy_mosaic, bayer_pat, black_level=512.0, white_level=16383.0)
    denoised_bayer = denoise_bayer_bm3d(packed_noisy)
    assert denoised_bayer.shape == clean.shape

    # Compare PSNR of noisy RGB vs builtin_bm3d denoised
    rng = np.random.default_rng(19)
    noisy_rgb = np.clip(clean + rng.normal(0.0, 0.065, size=clean.shape).astype(np.float32), 0.0, 1.0)
    denoised_rgb = denoise_rgb_bm3d(noisy_rgb)
    psnr_noisy = _psnr(clean, noisy_rgb)
    psnr_den = _psnr(clean, denoised_rgb)
    assert psnr_den > psnr_noisy + 4.0  # Significant genuine noise reduction!
    assert _psnr(clean, denoised_bayer) > psnr_noisy + 2.5

    # 5. DeepPRIME / Camera Raw 18.7 Luminance-Only Amount (0..100%) blending
    assert camera_raw_amount_curve(0.0) == pytest.approx(0.0)
    assert camera_raw_amount_curve(25.0) == pytest.approx(0.4375, abs=1e-4)
    assert camera_raw_amount_curve(50.0) == pytest.approx(0.70, abs=1e-4)
    assert camera_raw_amount_curve(100.0) == pytest.approx(1.0)

    # Standard has noisy chroma speckle & higher luma; denoised has clean neutral chroma
    std_patch = np.full((16, 16, 3), [0.50, 0.30, 0.10], dtype=np.float32)  # y=0.30, strong color cast
    den_patch = np.full((16, 16, 3), [0.20, 0.20, 0.20], dtype=np.float32)  # y=0.20, 100% clean gray chroma
    b0 = blend_denoised_luminance(den_patch, std_patch, 0.0)
    assert np.allclose(b0, std_patch)
    b50 = blend_denoised_luminance(den_patch, std_patch, 50.0)
    # Luminance blends 70% toward denoised (0.3 * 0.30 + 0.7 * 0.20 = 0.23), while chroma stays 100% clean (R==G==B)!
    assert float(b50[8, 8, 0]) == pytest.approx(float(b50[8, 8, 1]), abs=1e-4)
    assert float(b50[8, 8, 1]) == pytest.approx(float(b50[8, 8, 2]), abs=1e-4)
    y_b50 = float((b50[8, 8, 0] + 2.0 * b50[8, 8, 1] + b50[8, 8, 2]) / 4.0)
    assert y_b50 == pytest.approx(0.23, abs=1e-3)

    # 6. Pluggable ONNX + denoise-model.json manifest discovery under DATA_DIR/models/denoise/
    models_dir = tmp_path / "models" / "denoise"
    models_dir.mkdir(parents=True)
    (models_dir / "rawnind_utnet2_bayer.onnx").write_bytes(b"fake-onnx-weights")
    (models_dir / "denoise-model.json").write_text(
        json.dumps(
            {
                "id": "rawnind-utnet2-bayer",
                "name": "RawNIND UtNet2 Bayer",
                "filename": "rawnind_utnet2_bayer.onnx",
                "cfa_type": "bayer",
                "input_layout": "rggb_4ch",
                "scale": 2,
                "tile_size": 512,
                "overlap": 64,
            }
        ),
        encoding="utf-8",
    )
    found = discover_denoise_models(tmp_path)
    found_ids = [m.model_id for m in found]
    assert "builtin_bm3d" in found_ids
    assert "rawnind-utnet2-bayer" in found_ids


def test_raw_ai_denoise_cache_and_linear_dng_export_validated_with_rawpy_and_exiftool(tmp_path: Path) -> None:
    """End-to-end cache write (.npz + ai_denoise_cache) and 16-bit Linear DNG export."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "denoise_lib"
    rng = np.random.default_rng(5)
    noisy = np.clip(
        np.full((96, 128, 3), [110, 130, 155], dtype=np.float32) + rng.normal(0, 18, (96, 128, 3)),
        0,
        255,
    ).astype(np.uint8)
    orig_path = _make_rgb_jpeg(lib_root / "high_iso.jpg", noisy, exif_make="Fujifilm", exif_model="X-T5")
    orig_bytes = orig_path.read_bytes()

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="DenoiseLib", root_path=str(lib_root)))
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])

    res = run_raw_ai_denoise(db, cfg, aid, model_id="builtin_bm3d", amount=75.0, apply_to_stack=True)
    assert res.cache_path.is_file()
    assert res.model_id == "builtin_bm3d"
    assert res.width == 128 and res.height == 96

    # Verify ai_denoise_cache DB row persisted cleanly
    with db.read_conn() as rconn:
        row = rconn.execute("SELECT * FROM ai_denoise_cache WHERE asset_id = ?", (aid,)).fetchone()
        assert row is not None
        assert row["model_id"] == "builtin_bm3d"
        assert int(row["width"]) == 128 and int(row["height"]) == 96

    # Export 16-bit Linear DNG and verify with BOTH rawpy AND exiftool
    dng_res = export_linear_dng(db, cfg, aid, amount=100.0)
    dng_path = Path(dng_res.output_path)
    assert dng_path.is_file()
    assert dng_path.suffix.lower() == ".dng"
    assert dng_res.width == 128 and dng_res.height == 96

    with rawpy.imread(str(dng_path)) as raw:
        dec16 = raw.postprocess(output_bps=16, gamma=(1, 1), no_auto_bright=True)
        assert dec16.shape == (96, 128, 3)
        assert dec16.dtype == np.uint16

    dng_tags = _exiftool_json(dng_path)
    assert dng_tags.get("IFD0:Make") == "Fujifilm"
    assert dng_tags.get("IFD0:Model") == "X-T5"
    assert dng_tags.get("ExifIFD:DateTimeOriginal") == "2026:03:15 14:20:00"
    assert orig_path.read_bytes() == orig_bytes  # Original 100% untouched!


# ============================================================================
# 3. Auto-Horizon Detector
# ============================================================================


def test_auto_horizon_detector_seascape_and_portrait_safety() -> None:
    """Verify Auto-Horizon levels tilted horizons accurately and refuses portraits/cluttered scenes."""
    # 1. Synthetic ocean horizon tilted +4.2 deg CW -> detects ~-4.2 deg leveling angle with high confidence
    seascape = np.zeros((320, 520, 3), dtype=np.uint8)
    seascape[:160] = [185, 212, 238]
    seascape[160:] = [35, 78, 118]
    mat = cv2.getRotationMatrix2D((260, 160), -4.2, 1.0)
    tilted = cv2.warpAffine(seascape, mat, (520, 320), borderMode=cv2.BORDER_REPLICATE)
    angle, conf = detect_horizon_angle(tilted)
    assert conf >= 0.65
    assert angle == pytest.approx(-4.2, abs=0.45)
    assert -MAX_HORIZON_ANGLE_DEG <= angle <= MAX_HORIZON_ANGLE_DEG

    # Applying detected angle levels the horizon back to ~0.0
    leveled = apply_parametric_recipe_fullres(tilted, ParametricRecipe(straighten_deg=angle))
    residual, _ = detect_horizon_angle(leveled)
    assert abs(residual) <= 0.45

    # 2. Portrait / soft circular scene with no horizon -> returns 0.0 (no erroneous rotation!)
    portrait = np.full((320, 260, 3), [50, 55, 62], dtype=np.uint8)
    cv2.ellipse(portrait, (130, 140), (65, 85), 0, 0, 360, (205, 165, 140), -1)
    p_angle, p_conf = detect_horizon_angle(portrait)
    assert p_angle == 0.0
    assert p_conf < 0.35


# ============================================================================
# 4. 3D LUT GPU Texture Export & <10ms Reference-Photo OKLab Look Transfer
# ============================================================================


def test_lut_gpu_texture_export_and_reference_match_lut(tmp_path: Path) -> None:
    """Verify exact 98,304-byte 32^3 RGB8 WebGL2 texture & fast local OKLab look transfer."""
    # 1. Built-in OKLab LUT -> exact 98,304 bytes
    raw_tex = export_lut_texture_rgb8("film_portra_subtle")
    assert len(raw_tex) == 32 * 32 * 32 * 3 == 98_304
    tex_arr = np.frombuffer(raw_tex, dtype=np.uint8).reshape((32, 32, 32, 3))  # (B, G, R, 3)
    # Pure red corner [b=0, g=0, r=31] must stay red-dominant; pure blue corner [b=31, g=0, r=0] blue-dominant
    assert int(tex_arr[0, 0, 31, 0]) > int(tex_arr[0, 0, 31, 2]) + 100
    assert int(tex_arr[31, 0, 0, 2]) > int(tex_arr[31, 0, 0, 0]) + 100

    # 2. Custom 17^3 .cube LUT resamples smoothly to exact 32^3 (98,304 bytes)
    lines = ['TITLE "Identity 17"', "LUT_3D_SIZE 17"]
    axis17 = np.linspace(0.0, 1.0, 17)
    for b in axis17:
        for g in axis17:
            for r in axis17:
                lines.append(f"{r:.6f} {g:.6f} {b:.6f}")
    saved_17 = save_custom_lut(tmp_path, "Identity 17", "\n".join(lines))
    tex_17_as_32 = export_lut_texture_rgb8(saved_17.id, data_dir=tmp_path)
    assert len(tex_17_as_32) == 98_304
    arr_id = np.frombuffer(tex_17_as_32, dtype=np.uint8).reshape((32, 32, 32, 3))
    assert tuple(int(c) for c in arr_id[0, 0, 0]) == (0, 0, 0)
    assert tuple(int(c) for c in arr_id[31, 31, 31]) == (255, 255, 255)

    # 3. Reference-Photo OKLab Look Transfer (<10 ms typical, generous CI bound <150 ms)
    rng = np.random.default_rng(101)
    src_cool = np.clip(
        np.stack(
            [
                rng.integers(70, 140, size=(64, 64)),
                rng.integers(95, 165, size=(64, 64)),
                rng.integers(120, 210, size=(64, 64)),
            ],
            axis=-1,
        ),
        0,
        255,
    ).astype(np.uint8)
    ref_warm = np.clip(
        np.stack(
            [
                rng.integers(160, 240, size=(64, 64)),
                rng.integers(115, 190, size=(64, 64)),
                rng.integers(55, 115, size=(64, 64)),
            ],
            axis=-1,
        ),
        0,
        255,
    ).astype(np.uint8)

    t0 = time.perf_counter()
    matched_info = build_reference_match_lut(src_cool, ref_warm, name="Golden Sunset Match", data_dir=tmp_path)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 150.0
    assert matched_info.id.startswith("custom_")
    assert (tmp_path / "luts" / f"{matched_info.id}.cube").is_file()

    # Applying the matched LUT shifts cool source significantly warmer (R - B increases!)
    transferred = apply_lut_to_rgb(src_cool, matched_info.id, strength=1.0, data_dir=tmp_path)
    before_rb = float(src_cool[..., 0].mean() - src_cool[..., 2].mean())
    after_rb = float(transferred[..., 0].mean() - transferred[..., 2].mean())
    assert after_rb > before_rb + 15.0


# ============================================================================
# 5. Unified Exporters (Book Straightness + Gallery Edits/Per-File .enc) & Delta Taste
# ============================================================================


def test_book_exporter_straighten_has_zero_black_corners_and_gallery_applies_edits(tmp_path: Path) -> None:
    """Verify book_exporter uses unified linear pipeline (no black straightened corners)
    and gallery_exporter applies active edit_stacks + per-file binary .webp.enc."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "export_lib"
    bright_photo = np.full((600, 800, 3), [215, 150, 95], dtype=np.uint8)
    _make_rgb_jpeg(lib_root / "warm_scene.jpg", bright_photo)

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="ExportLib", root_path=str(lib_root)))
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()["id"])

    # Apply 6-degree straighten + B&W Tri-X LUT
    with db.write_tx() as wconn:
        edits_q.save_edit_stack(
            wconn,
            aid,
            ParametricRecipe(straighten_deg=6.0, lut_id="film_trix_bw", lut_strength=1.0),
        )
        book = books_q.create_photo_book(
            wconn,
            PhotoBookCreateRequest(title="Straight Book", page_width_mm=200.0, page_height_mm=150.0, bleed_mm=0.0),
        )
        # Assign to 1up_full_bleed spread so corners of spread == corners of straightened photo
        from mirrormere.models import SpreadCreateRequest

        book = books_q.add_spread(wconn, book.id, SpreadCreateRequest(template="1up_full_bleed"))
        assert book is not None
        books_q.upsert_slot(wconn, book.id, book.spreads[-1].id, SlotAssignRequest(slot_index=0, asset_id=aid))

        col = col_q.create_collection(wconn, CollectionCreate(name="Edited Gallery"))
        col_q.add_collection_items(wconn, col.id, [aid])

    # 1. Book spread JPEG export: ALL 4 corners of full-bleed spread must be bright monochrome, ZERO black triangles!
    zip_res = export_photo_book(db, cfg, book.id, BookExportRequest(format="spread_jpegs"))
    with zipfile.ZipFile(zip_res.output_path, "r") as zf, Image.open(
        io.BytesIO(zf.read("spread_002.jpg"))
    ) as sp_im:
        sp_arr = np.asarray(sp_im.convert("RGB"), dtype=np.uint8)
    for cy, cx in ((4, 4), (4, sp_arr.shape[1] - 5), (sp_arr.shape[0] - 5, 4), (sp_arr.shape[0] - 5, sp_arr.shape[1] - 5)):
        px = sp_arr[cy, cx]
        assert int(px.mean()) > 90, f"Black corner leaked at ({cy}, {cx}): {px}"
        # Monochrome LUT applied cleanly in book export too!
        assert abs(int(px[0]) - int(px[2])) <= 6

    # 2. Static Gallery export applies active edit stack (B&W LUT) & writes per-file .webp.enc
    gal_out = tmp_path / "enc_gal"
    pw = "GalleryPass!2026"
    gal_res = export_static_web_gallery(
        db,
        cfg,
        col.id,
        StaticGalleryExportRequest(title="Monochrome Show", output_dir=str(gal_out), password=pw),
    )
    assert gal_res.encrypted is True
    assert (gal_out / "manifest.enc").is_file()
    assert (gal_out / "images" / "0001.webp.enc").is_file()
    assert (gal_out / "thumbs" / "0001.webp.enc").is_file()
    # Lightweight index.html (not embedding base64 photo payloads!)
    assert (gal_out / "index.html").stat().st_size < 16_384

    env = json.loads((gal_out / "manifest.enc").read_text(encoding="utf-8"))
    manifest = decrypt_gallery_envelope(env, pw)
    key = derive_gallery_key(pw, base64.b64decode(env["salt_b64"]), env["iterations"])
    plain_webp = decrypt_gallery_binary((gal_out / manifest["items"][0]["image_enc"]).read_bytes(), key)
    with Image.open(io.BytesIO(plain_webp)) as gal_im:
        gal_arr = np.asarray(gal_im.convert("RGB"), dtype=np.uint8)
    # Monochrome LUT applied -> R ~= G ~= B (original was strongly warm orange [215, 150, 95]!)
    assert abs(float(gal_arr[..., 0].mean()) - float(gal_arr[..., 2].mean())) < 8.0


def test_taste_profile_uses_cached_luma_hist_16_and_delta_aware_exposure(tmp_path: Path) -> None:
    """Verify taste_profile reads assets.luma_hist_16 directly (0 disk proxies) & computes delta-aware EV."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "taste_delta_lib"
    _make_rgb_jpeg(lib_root / "dark_1.jpg", np.full((64, 64, 3), 50, dtype=np.uint8))
    _make_rgb_jpeg(lib_root / "dark_2.jpg", np.full((64, 64, 3), 55, dtype=np.uint8))
    _make_rgb_jpeg(lib_root / "well_exposed_target.jpg", np.full((64, 64, 3), 140, dtype=np.uint8))

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="TasteDelta", root_path=str(lib_root)))
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        by_fn = {str(r["filename"]): int(r["id"]) for r in rconn.execute("SELECT id, filename FROM assets").fetchall()}

    d1, d2, tgt = by_fn["dark_1.jpg"], by_fn["dark_2.jpg"], by_fn["well_exposed_target.jpg"]

    # Populate ONLY `assets.luma_hist_16` blobs (ZERO proxy files on disk!)
    dark_hist = np.zeros(16, dtype=np.uint8)
    dark_hist[3] = 255  # ~56/255 dark photo
    well_hist = np.zeros(16, dtype=np.uint8)
    well_hist[8] = 255  # ~136/255 well-exposed photo

    with db.write_tx() as wconn:
        wconn.execute("UPDATE assets SET luma_hist_16 = ? WHERE id IN (?, ?)", (dark_hist.tobytes(), d1, d2))
        wconn.execute("UPDATE assets SET luma_hist_16 = ? WHERE id = ?", (well_hist.tobytes(), tgt))
        # User lifted both dark photos heavily by +1.4 EV to reach normal brightness!
        edits_q.save_edit_stack(wconn, d1, ParametricRecipe(exposure_ev=1.4, contrast=10.0))
        edits_q.save_edit_stack(wconn, d2, ParametricRecipe(exposure_ev=1.4, contrast=10.0))

    pred = predict_personal_style(db, cfg, tgt)
    # Critical delta-aware assertion: target is ALREADY well-exposed, so it MUST NOT blindly get +1.4 EV!
    assert pred.recipe.exposure_ev < 0.35
    assert "luminance distribution" in pred.explanation.lower()


# ============================================================================
# 6. Extended API Routes (Batch Edits, Auto-Horizon, Denoise, LUT Texture,
#    Virtual Copies, Edit Presets / House Style, Proxy Rev Bump)
# ============================================================================


def test_v5_edits_xmp_api_batch_develop_horizon_denoise_luts_virtual_copies_and_presets(tmp_path: Path) -> None:
    """End-to-end FastAPI test covering all new Phase 1 endpoints in edits_xmp.py."""
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "api_lib"

    seascape = np.zeros((240, 360, 3), dtype=np.uint8)
    seascape[:120] = [190, 215, 240]
    seascape[120:] = [35, 80, 125]
    mat = cv2.getRotationMatrix2D((180, 120), -3.0, 1.0)
    tilted = cv2.warpAffine(seascape, mat, (360, 240), borderMode=cv2.BORDER_REPLICATE)

    _make_rgb_jpeg(lib_root / "photo_1.jpg", tilted, exif_make="Sony", exif_model="ILCE-7M4")
    _make_rgb_jpeg(
        lib_root / "photo_2.jpg",
        np.full((240, 360, 3), [220, 145, 75], dtype=np.uint8),
        exif_make="Sony",
        exif_model="ILCE-7M4",
    )

    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="APILib", root_path=str(lib_root)))
    reconcile_library(db, lib.id, enqueue_downstream=False)
    with db.read_conn() as rconn:
        aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY filename ASC").fetchall()]
    a1, a2 = aids

    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
    )

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Saving edits bumps edit_proxy_rev & enqueues edit_proxy_gen
            r_put = client.put(
                f"/api/assets/{a1}/edits",
                json={"recipe": {"exposure_ev": 0.3, "crop_x": 0.1, "crop_y": 0.1, "crop_w": 0.8, "crop_h": 0.8}},
                headers=headers,
            )
            assert r_put.status_code == 200
            with db.read_conn() as rconn:
                rev1 = int(rconn.execute("SELECT edit_proxy_rev FROM assets WHERE id = ?", (a1,)).fetchone()[0])
                ep_job = rconn.execute(
                    "SELECT lane, job_type FROM jobs WHERE asset_id = ? AND job_type = 'edit_proxy_gen'",
                    (a1,),
                ).fetchone()
            assert rev1 >= 1
            assert ep_job is not None and ep_job["lane"] == "thumbs"

            # 2. Presets + 1-click House Style exclusivity
            p1 = client.post(
                "/api/presets",
                json={
                    "name": "Editorial Warm",
                    "category": "portrait",
                    "recipe": {"contrast": 14.0, "temp_shift": 10.0, "lut_id": "film_portra_subtle"},
                    "is_house_style": True,
                },
                headers=headers,
            )
            assert p1.status_code == 200
            assert p1.json()["is_house_style"] is True

            p2 = client.post(
                "/api/presets",
                json={
                    "name": "Crisp Monochrome",
                    "category": "bw",
                    "recipe": {"contrast": 22.0, "lut_id": "film_trix_bw", "lut_strength": 0.9},
                    "is_house_style": True,
                },
                headers=headers,
            )
            assert p2.status_code == 200
            presets_list = client.get("/api/presets").json()
            assert len(presets_list) == 2
            assert sum(1 for p in presets_list if p["is_house_style"]) == 1
            assert presets_list[0]["name"] == "Crisp Monochrome"

            # 3. Batch Edits: House Style preserves per-photo crop_x=0.1 on a1!
            r_hs = client.post(
                "/api/assets/batch-edits",
                json={"asset_ids": [a1, a2], "mode": "house_style"},
                headers=headers,
            )
            assert r_hs.status_code == 200
            assert r_hs.json()["updated_count"] == 2
            assert r_hs.json()["preset_applied"] == "Crisp Monochrome"
            a1_edits = client.get(f"/api/assets/{a1}/edits").json()
            assert a1_edits["active_stack"]["recipe"]["lut_id"] == "film_trix_bw"
            assert a1_edits["active_stack"]["recipe"]["crop_x"] == pytest.approx(0.1)

            # Relative batch develop adds +0.4 EV on top of existing recipes
            r_rel = client.post(
                "/api/assets/batch-edits",
                json={"asset_ids": [a1, a2], "mode": "relative", "adjustments": {"exposure_ev": 0.4}},
                headers=headers,
            )
            assert r_rel.status_code == 200
            a2_edits = client.get(f"/api/assets/{a2}/edits").json()
            assert a2_edits["active_stack"]["recipe"]["exposure_ev"] == pytest.approx(0.4)

            # 4. Batch Auto-Horizon detects & applies straighten_deg on tilted seascape a1
            r_hor = client.post(
                "/api/assets/batch-auto-horizon",
                json={"asset_ids": [a1], "apply": True},
                headers=headers,
            )
            assert r_hor.status_code == 200
            h_item = r_hor.json()["items"][0]
            assert h_item["applied"] is True
            assert h_item["angle_deg"] == pytest.approx(-3.0, abs=0.5)

            # 5. Virtual Copies: create, list, activate, delete
            vc1 = client.post(
                f"/api/assets/{a2}/virtual-copies",
                json={"label": "High Contrast B&W", "recipe": {"contrast": 45.0, "saturation": -100.0}},
                headers=headers,
            )
            assert vc1.status_code == 200
            vc1_id = vc1.json()["id"]
            assert len(client.get(f"/api/assets/{a2}/virtual-copies").json()) == 1

            act = client.post(f"/api/assets/{a2}/virtual-copies/{vc1_id}/activate", headers=headers)
            assert act.status_code == 200
            assert act.json()["is_active"] is True
            assert client.get(f"/api/assets/{a2}/edits").json()["active_stack"]["recipe"]["saturation"] == -100.0

            assert client.delete(f"/api/assets/{a2}/virtual-copies/{vc1_id}", headers=headers).status_code == 200
            assert client.get(f"/api/assets/{a2}/virtual-copies").json() == []

            # 6. LUT Texture (98,304 bytes + X-Lut-Size: 32) & Reference Match
            r_tex = client.get("/api/luts/film_classic_chrome/texture")
            assert r_tex.status_code == 200
            assert r_tex.headers.get("x-lut-size") == "32"
            assert len(r_tex.content) == 98_304

            r_match = client.post(
                "/api/luts/match-reference",
                json={
                    "source_asset_id": a1,
                    "reference_asset_id": a2,
                    "name": "Warm Photo 2 Look",
                    "apply_to_source": True,
                },
                headers=headers,
            )
            assert r_match.status_code == 200
            matched_lut_id = r_match.json()["id"]
            assert len(client.get(f"/api/luts/{matched_lut_id}/texture").content) == 98_304

            # 7. RAW AI Denoise (sync + status + batch queue + Linear DNG export)
            r_den = client.post(
                f"/api/assets/{a1}/denoise",
                json={"model_id": "builtin_bm3d", "amount": 60.0, "sync_execute": True},
                headers=headers,
            )
            assert r_den.status_code == 200
            assert r_den.json()["status"] == "cached"
            assert r_den.json()["model_id"] == "builtin_bm3d"

            r_st = client.get(f"/api/assets/{a1}/denoise/status")
            assert r_st.status_code == 200
            assert r_st.json()["status"] == "cached"

            r_bden = client.post(
                "/api/assets/batch-denoise",
                json={"asset_ids": [a1, a2], "model_id": "builtin_bm3d", "sync_execute": False},
                headers=headers,
            )
            assert r_bden.status_code == 200
            assert r_bden.json()["cached_count"] == 1
            assert r_bden.json()["queued_count"] == 1

            r_dng = client.post(
                f"/api/assets/{a1}/export-dng",
                json={"amount": 100.0},
                headers=headers,
            )
            assert r_dng.status_code == 200
            assert Path(r_dng.json()["output_path"]).is_file()

            # Delete preset cleanup
            assert client.delete(f"/api/presets/{p1.json()['id']}", headers=headers).status_code == 200
    finally:
        db.close()


def test_straighten_auto_inscribed_crop_has_zero_black_edges_and_preserves_aspect() -> None:
    """Straightening any aspect ratio must auto-crop inward with zero dark wedges and preserve AR."""
    import math

    from mirrormere.imaging.linear_pipeline import _largest_rotated_inscribed_rect

    for w, h in [(600, 400), (400, 600), (640, 360)]:
        # Bright uniform frame so any out-of-bounds black pixel would stand out immediately
        src = np.full((h, w, 3), 200, dtype=np.uint8)
        for deg in (-1.5, 2.4, -7.5, 15.0):
            iw, ih = _largest_rotated_inscribed_rect(w, h, math.radians(deg))
            assert iw < w and ih < h
            # Preserves original aspect ratio within rounding tolerance
            assert (iw / ih) == pytest.approx(w / h, rel=0.015)

            out = apply_parametric_recipe_fullres(src, ParametricRecipe(straighten_deg=deg))
            assert out.shape[:2] == (ih, iw)
            # Zero black corners anywhere along top, bottom, left, right edges
            assert int(out.min()) >= 195
