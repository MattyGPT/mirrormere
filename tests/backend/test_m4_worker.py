"""Comprehensive synthetic tests for Milestone 4 worker features:
Darktable/Lightroom/DxO XMP exporter (validated with real exiftool),
5-layer cloud guardrails, EXIF-stripped proxy uploads, Gemini edit/burst proposals,
and Nano Banana 3 lossless generative variants.

Zero access to ~/photos: all tests use temporary synthetic fixtures in pytest tmp_path.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import dedup_bursts as dedup_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    AssetUpdateRequest,
    CloudApproveRequest,
    LibraryCreate,
    ParametricRecipe,
    XmpExportRequest,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    execute_cloud_job,
    list_gemini_models,
    test_gemini_api_key,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.xmp_exporter import (
    export_xmp_assets,
    write_shadow_xmp,
)
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import SUPERVISOR_DEFAULT_LANES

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
    assert 4 in res.applied_versions
    set_secret(
        GEMINI_API_KEY_NAME,
        "AIzaSyTESTKEY000000000000000000000001234",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    return db, cfg


def _create_gps_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (1600, 1200),
    color: tuple[int, int, int] = (55, 110, 165),
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, size[0] - 40, size[1] - 40], outline=(240, 210, 120), width=8)
    draw.ellipse([size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4], fill=(200, 85, 65))

    exif = Image.Exif()
    exif[0x010F] = "Sony"
    exif[0x0110] = "ILCE-7M4"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = "2025:06:15 18:30:00"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (IFDRational(48, 1), IFDRational(8, 1), IFDRational(1375, 100))
    gps_ifd[3] = "E"
    gps_ifd[4] = (IFDRational(11, 1), IFDRational(34, 1), IFDRational(3198, 100))

    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _make_png_bytes(size: tuple[int, int] = (1024, 768)) -> bytes:
    img = Image.new("RGB", size, color=(70, 150, 110))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(255, 255, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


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
            p_dir.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def _run_exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool is required for XMP/EXIF verification"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert isinstance(parsed, list) and len(parsed) == 1
    return dict(parsed[0])


class _MockCloudTransport:
    """Mock CloudTransport capturing all outgoing buffers and returning configurable payloads."""

    def __init__(
        self,
        *,
        json_response: dict[str, Any] | None = None,
        cleanup_png: bytes | None = None,
    ) -> None:
        self.json_response = json_response or {}
        self.cleanup_png = cleanup_png or _make_png_bytes()
        self.captured_images: list[tuple[bytes, str]] = []
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.captured_images.extend(images)
        self.calls.append({"fn": "generate_json", "model_id": model_id, "image_count": len(images)})
        return CloudJsonResponse(
            data=self.json_response,
            input_tokens=1200,
            output_tokens=240,
            http_status=200,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse:
        self.captured_images.append((image_bytes, mime_type))
        self.calls.append(
            {
                "fn": "generate_image_cleanup",
                "model_id": model_id,
                "instruction": instruction,
                "output_resolution": output_resolution,
            }
        )
        with Image.open(io.BytesIO(self.cleanup_png)) as im:
            w, h = im.size
        return CloudImageResponse(
            png_bytes=self.cleanup_png,
            width=w,
            height=h,
            input_tokens=1150,
            output_tokens=180,
            image_tokens=1024,
            http_status=200,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {"id": "gemini-4-neon", "display_name": "Gemini 4 Neon"},
            {"id": "gemini-nano-banana-3", "display_name": "Nano Banana 3"},
        ]

    def test_key(self) -> tuple[bool, str]:
        return True, "Mock Gemini key valid"


# ---------------------------------------------------------------------------
# Test 1: XMP RDF/XML Interop Validated with Real exiftool
# ---------------------------------------------------------------------------


def test_xmp_rdf_xml_interop_validated_with_real_exiftool(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "xmp_lib"
    _create_gps_jpeg(lib_root / "2025" / "munich_portrait.jpg", size=(1600, 1200))

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="XMPLib", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.write_tx() as wconn:
            aid = int(wconn.execute("SELECT id FROM assets LIMIT 1").fetchone()[0])
            wconn.execute("UPDATE assets SET width = 1600, height = 1200 WHERE id = ?", (aid,))
            assets_q.update_asset(
                wconn,
                aid,
                AssetUpdateRequest(rating=5, flag="pick", user_caption="Golden hour at Marienplatz"),
            )
            wconn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_code, country_name, admin1_name, city_name,
                    neighborhood_or_landmark, display_path, source, confidence
                )
                VALUES (?, 'DE', 'Germany', 'Bavaria', 'Munich', 'Marienplatz',
                        'Germany > Bavaria > Munich > Marienplatz', 'exif_gps', 1.0)
                """,
                (aid,),
            )
            mc_id = int(
                wconn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('llama_server', 'qwen/qwen4-35b-a3b', 'vlm_tag')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            wconn.execute(
                """
                INSERT INTO vlm_annotations (
                    asset_id, model_config_id, is_active, scene_summary,
                    tags_json, raw_response_json
                )
                VALUES (?, ?, 1, 'Historic town square at sunset', '["architecture","sunset"]', '{}')
                """,
                (aid, mc_id),
            )
            # Confirmed face for MWG-RS region export
            emb = np.ones(512, dtype=np.float32)
            emb /= np.linalg.norm(emb)
            fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=aid,
                bbox_x=0.25,
                bbox_y=0.20,
                bbox_w=0.28,
                bbox_h=0.35,
                landmarks_5pt=[[0.3, 0.3], [0.45, 0.3], [0.38, 0.4], [0.32, 0.5], [0.44, 0.5]],
                det_score=0.96,
                quality_score=0.92,
                embedding_f32=emb.tobytes(),
            )
            faces_q.assign_face(wconn, fid, new_person_name="Alice Vance")

            recipe = ParametricRecipe(
                crop_x=0.10,
                crop_y=0.05,
                crop_w=0.80,
                crop_h=0.90,
                straighten_deg=2.5,
                exposure_ev=0.65,
                contrast=18.0,
                highlights=-25.0,
                shadows=30.0,
                temperature_k=5600,
                tint=5.0,
                vibrance=15.0,
            )
            ec_q.save_edit_stack(wconn, aid, recipe, source="user", note="Warm balance")

        shadow_path = write_shadow_xmp(db, cfg, aid)
        assert shadow_path.is_file()
        xml_text = shadow_path.read_text(encoding="utf-8")
        assert "darktable:history" not in xml_text

        tags = _run_exiftool_json(shadow_path)
        assert tags.get("XMP-xmp:CreatorTool") == "Mirrormere"
        assert int(tags.get("XMP-xmp:Rating", 0)) == 5
        assert tags.get("XMP-xmp:Label") == "Green"
        assert tags.get("XMP-photoshop:Country") == "Germany"
        assert tags.get("XMP-photoshop:State") == "Bavaria"
        assert tags.get("XMP-photoshop:City") == "Munich"

        # Every lr:hierarchicalSubject node mirrored into dc:subject
        hier = tags.get("XMP-lr:HierarchicalSubject", [])
        if isinstance(hier, str):
            hier = [hier]
        dc_subj = tags.get("XMP-dc:Subject", [])
        if isinstance(dc_subj, str):
            dc_subj = [dc_subj]
        assert "Location|Germany|Bavaria|Munich|Marienplatz" in hier
        assert "People|Alice Vance" in hier
        assert "Tags|architecture" in hier
        for h in hier:
            for node in h.split("|"):
                assert node in dc_subj

        # MWG-RS confirmed face regions with normalized center coords
        region_names = tags.get("XMP-mwg-rs:RegionName")
        assert region_names == "Alice Vance" or region_names == ["Alice Vance"]
        assert float(tags["XMP-mwg-rs:RegionAreaX"]) == pytest.approx(0.39, abs=1e-3)
        assert float(tags["XMP-mwg-rs:RegionAreaY"]) == pytest.approx(0.375, abs=1e-3)
        assert float(tags["XMP-mwg-rs:RegionAreaW"]) == pytest.approx(0.28, abs=1e-3)
        assert float(tags["XMP-mwg-rs:RegionAreaH"]) == pytest.approx(0.35, abs=1e-3)

        # Standard Adobe CRS parametric tags
        assert float(tags["XMP-crs:Exposure2012"]) == pytest.approx(0.65, abs=1e-2)
        assert float(tags["XMP-crs:CropLeft"]) == pytest.approx(0.10, abs=1e-3)
        assert float(tags["XMP-crs:CropRight"]) == pytest.approx(0.90, abs=1e-3)
        assert float(tags["XMP-crs:CropAngle"]) == pytest.approx(2.5, abs=1e-2)
        assert int(tags.get("XMP-crs:ColorTemperature") or tags["XMP-crs:Temperature"]) == 5600
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 2: XMP Export Modes (export_bundle Immutability, in_place Lock & Foreign Skip)
# ---------------------------------------------------------------------------


def test_xmp_export_bundle_immutability_and_in_place_foreign_guard(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "ro_xmp_lib"
    img1 = _create_gps_jpeg(lib_root / "trip" / "IMG_01.jpg", size=(640, 480))
    img2 = _create_gps_jpeg(lib_root / "trip" / "IMG_02.jpg", size=(640, 480))

    # Pre-existing foreign Lightroom sidecar next to IMG_01.jpg
    foreign_xmp = lib_root / "trip" / "IMG_01.xmp"
    foreign_content = '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description xmp:CreatorTool="Adobe Photoshop Lightroom"/></rdf:RDF></x:xmpmeta>'
    foreign_xmp.write_text(foreign_content, encoding="utf-8")

    before_snap = {
        str(p.relative_to(lib_root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(lib_root.rglob("*"))
        if p.is_file()
    }
    _chmod_tree(lib_root, writable=False)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="ROXmp", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY filename").fetchall()]

        # 1. Mode A export_bundle succeeds on chmod a-w source with zero source writes
        bundle_dir = tmp_path / "out_bundle"
        res_bundle = export_xmp_assets(
            db,
            cfg,
            XmpExportRequest(asset_ids=aids, mode="export_bundle", output_dir=str(bundle_dir)),
        )
        assert res_bundle.exported_count == 2
        assert (bundle_dir / "trip" / "IMG_01.jpg").is_file()
        assert (bundle_dir / "trip" / "IMG_01.xmp").is_file()
        assert (bundle_dir / "trip" / "IMG_02.xmp").is_file()

        after_snap = {
            str(p.relative_to(lib_root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(lib_root.rglob("*"))
            if p.is_file()
        }
        assert after_snap == before_snap

        # 2. Mode B sidecar_tree with darktable_ext naming
        dt_dir = tmp_path / "out_dt"
        res_dt = export_xmp_assets(
            db,
            cfg,
            XmpExportRequest(
                asset_ids=aids,
                mode="sidecar_tree",
                output_dir=str(dt_dir),
                naming_style="darktable_ext",
            ),
        )
        assert res_dt.exported_count == 2
        assert (dt_dir / "trip" / "IMG_01.jpg.xmp").is_file()
        assert not (dt_dir / "trip" / "IMG_01.jpg").exists()

        # 3. Mode C in_place hard-locked by default
        with pytest.raises(PermissionError):
            export_xmp_assets(
                db, cfg, XmpExportRequest(asset_ids=aids, mode="in_place", confirm_in_place=True)
            )

        # Unlock library + make writable -> still refuses without confirm_in_place=True
        _chmod_tree(lib_root, writable=True)
        with db.write_tx() as wconn:
            libs_q.set_library_allow_in_place_xmp(wconn, lib.id, True)

        with pytest.raises(PermissionError):
            export_xmp_assets(
                db, cfg, XmpExportRequest(asset_ids=aids, mode="in_place", confirm_in_place=False)
            )

        # Unlocked + confirmed: skips foreign IMG_01.xmp, writes IMG_02.xmp!
        res_inplace = export_xmp_assets(
            db,
            cfg,
            XmpExportRequest(
                asset_ids=aids,
                mode="in_place",
                confirm_in_place=True,
                overwrite_foreign=False,
            ),
        )
        assert res_inplace.exported_count == 1
        assert str(foreign_xmp) in res_inplace.skipped_foreign
        assert foreign_xmp.read_text(encoding="utf-8") == foreign_content
        assert (lib_root / "trip" / "IMG_02.xmp").is_file()
        assert img1.is_file() and img2.is_file()
    finally:
        _chmod_tree(lib_root, writable=True)
        db.close()


# ---------------------------------------------------------------------------
# Test 3: Zero Silent Cloud Calls (All Guardrail Blocks Logged to Ledger)
# ---------------------------------------------------------------------------


def test_cloud_guardrails_block_offline_expired_unapproved_budget_and_log_ledger(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "cloud_guard_lib"
    _create_gps_jpeg(lib_root / "a.jpg", size=(800, 600))
    _create_gps_jpeg(lib_root / "b.jpg", size=(800, 600))

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Guard", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY id").fetchall()]

        now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
        with db.write_tx() as wconn:
            ap = ec_q.create_cloud_approval_and_job(
                wconn,
                CloudApproveRequest(
                    operation_type="cloud_edit_propose",
                    asset_ids=[aids[0]],
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
                now_utc=now,
            )

        transport = _MockCloudTransport()

        # 1. Offline mode block
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"offline_mode": "true"})
        with pytest.raises(ec_q.CloudGuardrailError):
            execute_cloud_job(
                db,
                cfg,
                job_id=ap.job_id,
                job_type="cloud_edit_propose",
                approval_id=ap.approval_id,
                payload={"asset_ids": [aids[0]]},
                transport=transport,
                now_utc=now + timedelta(minutes=1),
            )
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"offline_mode": "false"})

        # 2. Unapproved asset_id block (attempting aids[1] using approval for aids[0])
        with pytest.raises(ec_q.CloudGuardrailError):
            execute_cloud_job(
                db,
                cfg,
                job_id=ap.job_id,
                job_type="cloud_edit_propose",
                approval_id=ap.approval_id,
                payload={"asset_ids": [aids[1]]},
                transport=transport,
                now_utc=now + timedelta(minutes=1),
            )

        # 2b. Tampered non-existent asset_id block (must still log cleanly without FK IntegrityError!)
        with pytest.raises(ec_q.CloudGuardrailError):
            execute_cloud_job(
                db,
                cfg,
                job_id=999999,
                job_type="cloud_edit_propose",
                approval_id=ap.approval_id,
                payload={"asset_ids": [999999]},
                transport=transport,
                now_utc=now + timedelta(minutes=1),
            )

        # 3. Exceeded monthly budget block
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"cloud_monthly_budget_usd": "0.0001"})
        with pytest.raises(ec_q.CloudGuardrailError):
            execute_cloud_job(
                db,
                cfg,
                job_id=ap.job_id,
                job_type="cloud_edit_propose",
                approval_id=ap.approval_id,
                payload={"asset_ids": [aids[0]]},
                transport=transport,
                now_utc=now + timedelta(minutes=1),
            )
        with db.write_tx() as wconn:
            settings_q.patch_settings(wconn, {"cloud_monthly_budget_usd": "25.0"})

        # 4. Expired approval block (+35 min > 30 min TTL)
        with pytest.raises(ec_q.CloudGuardrailError):
            execute_cloud_job(
                db,
                cfg,
                job_id=ap.job_id,
                job_type="cloud_edit_propose",
                approval_id=ap.approval_id,
                payload={"asset_ids": [aids[0]]},
                transport=transport,
                now_utc=now + timedelta(minutes=35),
            )

        # Transport MUST have received ZERO calls across all 4 blocked executions!
        assert len(transport.calls) == 0

        with db.read_conn() as rconn:
            summary = ec_q.get_cloud_spend_summary(rconn, limit=20)
            statuses = [e.status for e in summary.entries]
            assert "blocked_offline" in statuses
            assert "blocked_budget" in statuses
            assert statuses.count("blocked_unapproved") >= 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 4: EXIF-Stripped Proxy Upload + Clamped Edit Propose + Burst Score + Nano Banana 3
# ---------------------------------------------------------------------------


def test_cloud_stripped_proxy_clamped_edits_burst_score_and_nano_banana_3(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "cloud_exec_lib"
    p1 = _create_gps_jpeg(lib_root / "burst_1.jpg", size=(2400, 1800))
    p2 = _create_gps_jpeg(lib_root / "burst_2.jpg", size=(2400, 1800), color=(90, 120, 170))
    orig_sha1 = hashlib.sha256(p1.read_bytes()).hexdigest()
    assert p2.is_file()

    # Verify source original really HAS EXIF + GPS before upload
    orig_exif = _run_exiftool_json(p1)
    assert orig_exif.get("IFD0:Make") == "Sony"
    assert orig_exif.get("GPS:GPSLatitude") is not None

    try:
        assert "cloud_optin" in SUPERVISOR_DEFAULT_LANES
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="CloudExec", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.write_tx() as wconn:
            aids = [int(r["id"]) for r in wconn.execute("SELECT id FROM assets ORDER BY filename").fetchall()]
            bg_id = int(
                wconn.execute(
                    """
                    INSERT INTO burst_groups (
                        library_id, started_at_utc, ended_at_utc, frame_count,
                        representative_asset_id, best_asset_id
                    )
                    VALUES (?, '2025-06-15T18:30:00Z', '2025-06-15T18:30:01Z', 2, ?, ?)
                    RETURNING id
                    """,
                    (lib.id, aids[0], aids[0]),
                ).fetchone()["id"]
            )
            wconn.execute("UPDATE assets SET burst_group_id = ? WHERE id IN (?, ?)", (bg_id, aids[0], aids[1]))

        # 1. Mocked cloud_edit_propose with extreme values -> verify clamping + 0 EXIF/GPS in uploaded bytes!
        edit_transport = _MockCloudTransport(
            json_response={
                "title": "Crisp Sunset Polish",
                "rationale": "Subtle shadow lift and horizon leveling",
                "recipe": {
                    "exposure_ev": 3.9,  # MUST clamp to 1.5
                    "contrast": 95.0,  # MUST clamp to 35.0
                    "highlights": -80.0,  # MUST clamp to -50.0
                    "straighten_deg": 28.0,  # MUST clamp to 10.0
                    "vibrance": 60.0,  # MUST clamp to 35.0
                },
                "cleanup_suggestions": [
                    {
                        "title": "Remove Power Lines",
                        "rationale": "Clean upper sky",
                        "instruction": "Remove overhead power lines in the upper sky",
                        "target_bbox": [0.0, 0.0, 1.0, 0.25],
                    }
                ],
            }
        )
        with db.write_tx() as wconn:
            ap_edit = ec_q.create_cloud_approval_and_job(
                wconn,
                CloudApproveRequest(
                    operation_type="cloud_edit_propose",
                    asset_ids=[aids[0]],
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )

        assert run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=edit_transport) == 1
        assert len(edit_transport.captured_images) == 1

        # Inspect uploaded proxy buffer with real exiftool: MUST have 0 EXIF/GPS and <= 1024px!
        uploaded_bytes, uploaded_mime = edit_transport.captured_images[0]
        assert uploaded_mime == "image/jpeg"
        probe_file = tmp_path / "uploaded_proxy.jpg"
        probe_file.write_bytes(uploaded_bytes)
        uploaded_tags = _run_exiftool_json(probe_file)
        assert "IFD0:Make" not in uploaded_tags
        assert "IFD0:Model" not in uploaded_tags
        assert "ExifIFD:DateTimeOriginal" not in uploaded_tags
        assert not any("GPS" in k for k in uploaded_tags)
        with Image.open(probe_file) as up_im:
            assert max(up_im.size) <= ap_edit.max_proxy_long_edge <= 1024

        with db.read_conn() as rconn:
            edits = ec_q.get_asset_edits(rconn, aids[0])
            param_props = [p for p in edits.proposals if p.track == "parametric"]
            clean_props = [p for p in edits.proposals if p.track == "generative_cleanup"]
            assert len(param_props) == 1
            assert len(clean_props) == 1
            r_clamped = param_props[0].recipe
            assert r_clamped is not None
            assert r_clamped.exposure_ev == 1.5
            assert r_clamped.contrast == 35.0
            assert r_clamped.highlights == -50.0
            assert r_clamped.straighten_deg == 10.0
            assert r_clamped.vibrance == 35.0

        # 2. Mocked cloud_burst_score -> updates burst_groups.best_asset_id to aids[1]
        burst_transport = _MockCloudTransport(
            json_response={"best_asset_id": aids[1], "pick_reason": "Sharper eyes and cleaner framing"}
        )
        with db.write_tx() as wconn:
            ec_q.create_cloud_approval_and_job(
                wconn,
                CloudApproveRequest(
                    operation_type="cloud_burst_score",
                    asset_ids=aids,
                    burst_group_id=bg_id,
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
        assert run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=burst_transport) == 1
        with db.read_conn() as rconn:
            bg_detail = dedup_q.get_burst_group_detail(rconn, bg_id)
            assert bg_detail is not None
            assert bg_detail.group.best_asset_id == aids[1]

        # 3. Mocked cloud_cleanup_nano (Nano Banana 3) -> lossless PNG in DATA_DIR/variants/, original untouched!
        nano_transport = _MockCloudTransport(cleanup_png=_make_png_bytes((1024, 768)))
        with db.write_tx() as wconn:
            ec_q.create_cloud_approval_and_job(
                wconn,
                CloudApproveRequest(
                    operation_type="cloud_cleanup_nano",
                    asset_ids=[aids[0]],
                    instruction="Remove overhead power lines",
                    output_resolution="1K",
                    user_confirmed=True,
                ),
                data_dir=cfg.data_dir,
                use_keyring=False,
            )
        assert run_worker_once(db, cfg, lanes=("cloud_optin",), cloud_transport=nano_transport) == 1

        with db.read_conn() as rconn:
            variants = ec_q.list_asset_variants(rconn, aids[0])
            assert len(variants) == 1
            v = variants[0]
            assert v.variant_type == "generative_cleanup"
            assert v.format == "png"
            assert v.width == 1024 and v.height == 768
            variant_file = cfg.variants_dir / v.rel_path
            assert variant_file.is_file()
            with Image.open(variant_file) as vim:
                assert vim.format == "PNG"

            # Verify ledger recorded all 3 succeeded cloud operations
            spend = ec_q.get_cloud_spend_summary(rconn)
            assert spend.total_calls == 3
            assert spend.monthly_spent_usd > 0.0

        # Original file in library root is 100% bit-for-bit unchanged!
        assert hashlib.sha256(p1.read_bytes()).hexdigest() == orig_sha1

        # Verify exported key/model helper wrappers work cleanly with transport
        valid, msg = test_gemini_api_key("dummy", transport=nano_transport)
        assert valid is True and "valid" in msg.lower()
        models = list_gemini_models("dummy", transport=nano_transport)
        by_id = {m["id"]: m for m in models}
        assert "gemini-nano-banana-3" in by_id
        assert by_id["gemini-4-neon"]["supports_vision"] is True
        assert by_id["gemini-4-neon"]["supports_image_gen"] is False
        assert by_id["gemini-nano-banana-3"]["supports_vision"] is True
        assert by_id["gemini-nano-banana-3"]["supports_image_gen"] is True
    finally:
        db.close()
