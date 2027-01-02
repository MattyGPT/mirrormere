"""Offline unit & API integration tests for:
- Lensfun + curated Sony/Sigma/Tamron/Samyang optical profile resolution & pixel-accurate
  distortion, lateral CA, linear vignetting, and DxO-style radial Lens Sharpness
- DxO Smart Lighting & skin-safe ClearView Plus operators in the 32-bit linear pipeline
- Smart Auto Enhance v2 (face-aware spot metering, 2-axis WB tint, optional auto_optics,
  natural finish without forced LUT)
- House Style <-> My Darkroom Style fallback bridge
- On-demand batch endpoints (/api/assets/{id}/lens-optics, /api/assets/batch-auto-enhance,
  /api/assets/batch-lens-optics) and SD Card Import with auto_enhance + auto_lens_optics.
"""

from __future__ import annotations

import json
from pathlib import Path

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
from mirrormere.imaging.lens_optics import (
    LensMetadata,
    apply_lens_sharpness_perceptual,
    apply_optical_lens_corrections_linear,
    resolve_lens_optics,
)
from mirrormere.imaging.linear_pipeline import apply_parametric_recipe_linear
from mirrormere.models import LibraryCreate, ParametricRecipe
from mirrormere.worker.handlers.auto_advisor import suggest_local_auto_develop
from mirrormere.worker.handlers.scanner import reconcile_library


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate()
    return db, cfg


def _write_backlit_portrait_jpeg(path: Path, size: tuple[int, int] = (240, 180)) -> None:
    """Create a synthetic backlit portrait: bright cool-green sky + dark warm center face."""
    w, h = size
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    # Bright slightly green-tinted background sky (high DR)
    arr[:, :] = (210, 232, 205)
    # Dark shadowed portrait face box in center (x: 0.35..0.65, y: 0.30..0.70)
    x0, x1 = int(w * 0.35), int(w * 0.65)
    y0, y1 = int(h * 0.30), int(h * 0.70)
    arr[y0:y1, x0:x1] = (46, 36, 30)
    # Add fine checkerboard edges for sharpness tests
    for yy in range(y0 + 8, y1 - 8, 4):
        arr[yy : yy + 2, x0 + 8 : x1 - 8] = (72, 58, 48)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGB").save(path, format="JPEG", quality=92)


@pytest.mark.parametrize(
    ("camera_make", "camera_model", "lens_model", "focal_mm", "aperture"),
    [
        ("SONY", "ILCE-7CR", "FE 70-200mm F2.8 GM OSS II", 135.0, 2.8),
        ("SONY", "ILCE-7CR", "24-70mm F2.8 DG DN | Art 019", 35.0, 2.8),
        ("SONY", "ILCE-7CR", "E 50-400mm F4.5-6.3 A067", 200.0, 5.6),
        ("SONY", "ILCE-7CR", "FE 50mm F1.2 GM", 50.0, 1.4),
        ("SONY", "ILCE-7SM2", "SAMYANG AF 24-70mm F2.8", 24.0, 2.8),
        ("SONY", "DSC-RX100M5", "24-70mm F1.8-2.8", 24.0, 2.0),
        ("Panasonic", "DMC-GF1", "LUMIX G VARIO 14-45/F3.5-5.6", 14.0, 3.5),
    ],
)
def test_sony_kit_and_mft_lens_profile_matching(
    camera_make: str,
    camera_model: str,
    lens_model: str,
    focal_mm: float,
    aperture: float,
) -> None:
    resolved = resolve_lens_optics(
        LensMetadata(
            camera_make=camera_make,
            camera_model=camera_model,
            lens_model=lens_model,
            focal_length_mm=focal_mm,
            aperture=aperture,
            iso=400,
        )
    )
    assert resolved.matched is True
    assert resolved.profile_name
    assert resolved.source in ("lensfun", "builtin")
    assert resolved.distortion is not None
    assert 20.0 <= resolved.recommended_sharpness <= 65.0


def test_zeiss_aperture_slash_focal_and_alias_matching(tmp_path: Path) -> None:
    """Ensure Zeiss '1.8/85' notation matches Batis 85mm (via lang='en' alias) and never Batis 2/25."""
    from mirrormere.imaging import lens_optics as lo

    xml_path = tmp_path / "mil-zeiss-test.xml"
    xml_path.write_text(
        """<lensdatabase version="1">
          <lens>
            <maker>Zeiss</maker>
            <model>ZEISS Batis 2/25</model>
            <model lang="en">Batis 25mm f/2</model>
            <cropfactor>1</cropfactor>
            <calibration>
              <distortion model="ptlens" focal="25" a="0.01" b="-0.02" c="0.01"/>
            </calibration>
          </lens>
          <lens>
            <maker>Zeiss</maker>
            <model>E 85mm F1.8</model>
            <model lang="en">Batis 85mm f/1.8</model>
            <cropfactor>1</cropfactor>
            <calibration>
              <distortion model="ptlens" focal="85" a="-0.000588" b="-0.00021" c="0.024475"/>
            </calibration>
          </lens>
        </lensdatabase>""",
        encoding="utf-8",
    )
    parsed = lo._parse_lensfun_xml_file(xml_path)
    assert len(parsed) == 2
    assert "Batis 85mm f/1.8" in parsed[1].aliases
    assert lo._extract_focal_range_tokens("ZEISS Batis 1.8/85") == {"85"}
    assert lo._extract_focal_range_tokens("ZEISS Batis 2/25") == {"25"}


def test_lens_optics_linear_vignetting_distortion_and_radial_sharpness() -> None:
    h, w = 160, 240
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Create an image with optical corner falloff and fine detail in center + corner
    nx = (xx / (w - 1)) * 2.0 - 1.0
    ny = (yy / (h - 1)) * 2.0 - 1.0
    r2 = np.clip((nx * nx + ny * ny) * 0.5, 0.0, 1.0)
    base_lin = np.full((h, w, 3), 0.35, dtype=np.float32) * (1.0 - 0.35 * r2[..., None])
    # Add fine edges at both center and corner
    base_lin[60:100, 100:140:2, :] += 0.08
    base_lin[10:40, 10:40:2, :] += 0.08

    meta = LensMetadata(
        camera_make="SONY",
        camera_model="ILCE-7CR",
        lens_model="FE 70-200mm F2.8 GM OSS II",
        focal_length_mm=200.0,
        aperture=2.8,
        iso=400,
    )
    resolved = resolve_lens_optics(meta)
    assert resolved.matched is True
    corrected_lin = apply_optical_lens_corrections_linear(
        base_lin,
        resolved,
        distortion_strength=100.0,
        vignetting_strength=100.0,
        correct_ca=True,
    )
    assert corrected_lin.shape == base_lin.shape
    assert np.isfinite(corrected_lin).all()
    # Corners must be lifted (no black border artifacts from distortion crop, vignetting lifted)
    assert float(corrected_lin[2, 2].mean()) > float(base_lin[2, 2].mean())
    assert float(corrected_lin[0, 0].mean()) > 0.15

    # Perceptual radial DxO lens sharpness increases edge contrast without NaNs
    perc = np.clip(corrected_lin, 0.0, 1.0)
    sharpened = apply_lens_sharpness_perceptual(perc, strength=55.0, optics=resolved)
    assert sharpened.shape == perc.shape
    assert np.isfinite(sharpened).all()
    assert float(np.std(sharpened[10:40, 10:40])) > float(np.std(perc[10:40, 10:40]))


def test_smart_lighting_and_clearview_plus_linear_pipeline() -> None:
    h, w = 160, 200
    arr = np.full((h, w, 3), 215, dtype=np.uint8)
    # Dark shadowed subject region
    arr[40:120, 50:150] = (34, 30, 28)
    # Warm skin-tone patch inside subject
    arr[65:95, 85:115] = (176, 132, 108)
    # Hazy low-contrast region on left
    arr[20:140, 5:40] = (135, 145, 155)
    # Neutral recipe should be effectively identity
    neutral = apply_parametric_recipe_linear(arr, ParametricRecipe())
    assert np.max(np.abs(neutral.astype(np.int16) - arr.astype(np.int16))) <= 2

    # Smart Lighting lifts shadowed subject while taming bright background
    sl_out = apply_parametric_recipe_linear(arr, ParametricRecipe(smart_lighting=60.0)).astype(
        np.float32
    )
    assert float(sl_out[45:60, 55:80].mean()) > float(arr[45:60, 55:80].mean()) + 6.0
    assert float(sl_out[5:15, 100:180].mean()) < float(arr[5:15, 100:180].mean())

    # ClearView Plus deepens hazy contrast while preserving skin patch cleanly
    cv_out = apply_parametric_recipe_linear(arr, ParametricRecipe(clearview_plus=55.0)).astype(
        np.float32
    )
    assert float(cv_out[25:135, 10:35].mean()) < float(arr[25:135, 10:35].mean())
    # Skin patch should not be aggressively darkened/oversaturated
    skin_delta = abs(float(cv_out[70:90, 90:110].mean()) - float(arr[70:90, 90:110].mean()))
    assert skin_delta < 28.0


def test_smart_auto_enhance_v2_face_aware_and_api_routes(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_dir = tmp_path / "photos"
    for name in ("DSC0001.JPG", "DSC0002.JPG", "DSC0003.JPG"):
        _write_backlit_portrait_jpeg(lib_dir / name)

    with db.write_tx() as conn:
        lib = libs_q.create_library(
            conn, LibraryCreate(name="Sony Shoots", root_path=str(lib_dir))
        )
    reconcile_library(db, lib.id)

    with db.write_tx() as conn:
        rows = conn.execute("SELECT id FROM assets ORDER BY id ASC").fetchall()
        assert len(rows) == 3
        asset_ids = [int(r["id"]) for r in rows]
        asset_id = asset_ids[0]
        # Populate Sony A7CR + GM II lens EXIF + detected face bounding box
        conn.execute(
            """
            INSERT INTO asset_metadata (
                asset_id, camera_make, camera_model, lens_model,
                focal_length_mm, aperture_fnumber, iso, raw_exif_json, extractor_version
            ) VALUES (?, 'SONY', 'ILCE-7CR', 'FE 70-200mm F2.8 GM OSS II', 135.0, 2.8, 800, '{}', 'test')
            ON CONFLICT(asset_id) DO UPDATE SET
                camera_make = excluded.camera_make,
                camera_model = excluded.camera_model,
                lens_model = excluded.lens_model,
                focal_length_mm = excluded.focal_length_mm,
                aperture_fnumber = excluded.aperture_fnumber,
                iso = excluded.iso
            """,
            (asset_id,),
        )
        mc_id = int(
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type)
                VALUES ('onnx_local', 'buffalo_l', 'face_embed')
                RETURNING id
                """
            ).fetchone()["id"]
        )
        conn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, det_score, quality_score, embedding_f32, entity_type
            ) VALUES (?, ?, 0.35, 0.30, 0.30, 0.40, '[]', 0.96, 0.9, ?, 'person')
            """,
            (asset_id, mc_id, b"\x00" * 2048),
        )

    # 1. Face-aware Smart Auto Enhance v2 without forced LUT
    auto_res = suggest_local_auto_develop(
        db,
        cfg,
        asset_id,
        include_film_look=False,
        auto_optics=True,
    )
    assert auto_res.recipe.lut_id is None
    assert auto_res.recipe.smart_lighting > 0.0
    assert auto_res.recipe.shadows > 0.0 or auto_res.recipe.exposure_ev > 0.0
    assert auto_res.recipe.lens_correction is True
    assert auto_res.recipe.lens_sharpness >= 20.0
    assert auto_res.metrics["face_count"] == 1.0

    # 2. Seed 3 user-edited photos (NO explicit House Style preset) to test My Darkroom Style fallback
    for idx, aid in enumerate(asset_ids):
        with db.write_tx() as conn:
            edits_q.save_edit_stack(
                conn,
                aid,
                ParametricRecipe(contrast=12.0, highlights=-15.0, shadows=9.0),
                source="user",
                note=f"Seed edit {idx}",
            )

    app = create_app(db=db, config=cfg)
    client = TestClient(app)
    boot = client.get("/api/bootstrap")
    assert boot.status_code == 200
    headers = {CSRF_HEADER: boot.json()["csrf_token"]}

    # 3. GET /api/assets/{id}/lens-optics
    optics_resp = client.get(f"/api/assets/{asset_id}/lens-optics")
    assert optics_resp.status_code == 200
    optics_data = optics_resp.json()
    assert optics_data["matched"] is True
    assert "70-200" in optics_data["profile_name"]
    assert optics_data["camera_model"] == "ILCE-7CR"

    # 4. POST /api/assets/batch-lens-optics (on-demand!)
    batch_opt_resp = client.post(
        "/api/assets/batch-lens-optics",
        json={"asset_ids": [asset_id], "enable": True, "apply_recommended_sharpness": True},
        headers=headers,
    )
    assert batch_opt_resp.status_code == 200
    assert batch_opt_resp.json()["updated_count"] == 1
    assert batch_opt_resp.json()["matched_profiles_count"] == 1

    # 5. POST /api/assets/batch-auto-enhance (on-demand!)
    batch_auto_resp = client.post(
        "/api/assets/batch-auto-enhance",
        json={"asset_ids": [asset_id], "include_film_look": False, "auto_optics": False},
        headers=headers,
    )
    assert batch_auto_resp.status_code == 200
    assert batch_auto_resp.json()["updated_count"] == 1

    # 6. POST /api/assets/batch-edits mode=house_style falls back cleanly to My Darkroom Style
    # Re-apply user stack on asset_id so all 3 assets have active user edits for taste profile
    with db.write_tx() as conn:
        edits_q.save_edit_stack(
            conn,
            asset_id,
            ParametricRecipe(contrast=12.0, highlights=-15.0, shadows=9.0),
            source="user",
            note="Restore user edit",
        )
    hs_resp = client.post(
        "/api/assets/batch-edits",
        json={"asset_ids": [asset_id], "mode": "house_style"},
        headers=headers,
    )
    assert hs_resp.status_code == 200
    assert hs_resp.json()["updated_count"] == 1
    assert "My Darkroom Style" in (hs_resp.json()["preset_applied"] or "")

    # 7. SD Card Import with auto_enhance=True + auto_lens_optics=True
    sd_dir = tmp_path / "sd_card" / "DCIM" / "100MSDCF"
    _write_backlit_portrait_jpeg(sd_dir / "DSC09999.JPG", size=(256, 192))
    imp_resp = client.post(
        "/api/import/execute",
        json={
            "source_dir": str(tmp_path / "sd_card" / "DCIM"),
            "target_library_id": lib.id,
            "folder_template": "{YYYY}/{Shoot}",
            "shoot_name": "LifeTeen Test",
            "auto_enhance": True,
            "auto_lens_optics": True,
            "enqueue_downstream": False,
        },
        headers=headers,
    )
    assert imp_resp.status_code == 200
    imp_data = imp_resp.json()
    assert imp_data["imported_count"] == 1
    assert imp_data["auto_enhanced_count"] == 1
    assert imp_data["optics_applied_count"] == 1
    imported_id = imp_data["imported_asset_ids"][0]
    with db.read_conn() as rconn:
        st = edits_q.get_active_edit_stack(rconn, imported_id)
        assert st is not None
        assert st.recipe.lens_correction is True
        assert st.recipe.lens_sharpness > 0.0
        # Ensure recipe serializes cleanly
        assert json.loads(st.recipe.model_dump_json())["lens_correction"] is True
