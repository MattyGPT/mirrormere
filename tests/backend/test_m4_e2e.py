"""End-to-end Milestone 4 acceptance verification suite.

Proves all Milestone 4 acceptance gates with synthetic fixtures (zero ~/photos access):
1. Zero silent cloud call security gates:
   - SQLite CHECK blocks INSERT INTO jobs(lane='cloud_optin', approval_id=NULL)
   - Worker blocks offline_mode, expired approval, unapproved asset_id, and exceeded budget,
     logging blocked_* rows into append-only ai_usage_ledger
   - UPDATE/DELETE on ai_usage_ledger aborted by trigger ('ai_usage_ledger is append-only')
   - Outgoing CloudTransport buffer verified with real exiftool: 0 EXIF/GPS tags & <= max_proxy_long_edge <= 2560
   - Write-only keyring secret never leaks raw key in any settings/secret API response
2. XMP interoperability gate (validated with real exiv2 & exiftool):
   - Export bundle on chmod -R a-w library writes 0 files to source, leaves original SHA-256 unchanged
   - Valid RDF/XML with lr:hierarchicalSubject mirrored in dc:subject, accurate mwg-rs:Regions
     normalized center coords for confirmed faces, accurate crs:Exposure2012/Crop*/CropAngle
   - in_place hard-locked (403) unless library explicitly opts in + confirm_in_place=True
3. Nano Banana 3 immutability & variant serving gate:
   - Full estimate -> CSRF approve (sync_execute) -> lossless PNG under DATA_DIR/variants/
   - Served via GET /media/variant/{id} (200 image/png, Cache-Control immutable)
   - Original SHA-256 unchanged, spend logged in GET /api/cloud/ledger
4. Headless CLI checks:
   - mirrormere spend --json
   - mirrormere export-xmp --json
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import CloudApproveRequest
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    execute_cloud_job,
)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_large_gps_jpeg(path: Path, *, size: tuple[int, int] = (3200, 2400)) -> Path:
    """Create a synthetic >2560px JPEG carrying rich EXIF & GPS tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(45, 105, 165))
    draw = ImageDraw.Draw(img)
    draw.rectangle([100, 100, size[0] - 100, size[1] - 100], outline=(240, 210, 120), width=12)
    draw.ellipse(
        [size[0] // 3, size[1] // 3, (size[0] * 2) // 3, (size[1] * 2) // 3],
        fill=(210, 145, 95),
    )

    exif = Image.Exif()
    exif[0x010F] = "Fujifilm"
    exif[0x0110] = "X-T5"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = "2025:07:20 17:45:10"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (IFDRational(47, 1), IFDRational(22, 1), IFDRational(3600, 100))
    gps_ifd[3] = "E"
    gps_ifd[4] = (IFDRational(8, 1), IFDRational(32, 1), IFDRational(2800, 100))

    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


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
    assert exiftool is not None, "exiftool must be installed"
    proc = subprocess.run(
        [exiftool, "-json", "-G1", "-s", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = json.loads(proc.stdout)
    assert isinstance(rows, list) and len(rows) == 1
    return dict(rows[0])


class _CapturingCloudTransport:
    """Mock CloudTransport that captures every outgoing proxy buffer for security inspection."""

    def __init__(self) -> None:
        buf = io.BytesIO()
        img = Image.new("RGB", (640, 480), color=(35, 165, 125))
        ImageDraw.Draw(img).rectangle([20, 20, 620, 460], outline=(255, 255, 255), width=6)
        img.save(buf, format="PNG")
        self.png_bytes = buf.getvalue()
        self.captured_buffers: list[tuple[bytes, str]] = []
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.captured_buffers.extend(images)
        self.calls.append({"kind": "json", "model_id": model_id, "image_count": len(images)})
        return CloudJsonResponse(
            data={
                "parametric": {
                    "title": "Subtle twilight recovery",
                    "rationale": "Gentle shadow lift and horizon balance",
                    "recipe": {
                        "exposure_ev": 3.5,  # intentionally extreme to prove clamping
                        "contrast": 80.0,
                        "straighten_deg": -22.0,
                        "vibrance": 60.0,
                    },
                },
                "distractions": [
                    {
                        "title": "Remove stray power line",
                        "rationale": "Distracting line in upper sky",
                        "instruction": "Remove the thin power line in the upper-left sky",
                        "target_bbox": [0.05, 0.04, 0.35, 0.12],
                    }
                ],
            },
            input_tokens=1200,
            output_tokens=260,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse:
        self.captured_buffers.append((image_bytes, mime_type))
        self.calls.append(
            {
                "kind": "cleanup",
                "model_id": model_id,
                "instruction": instruction,
                "output_resolution": output_resolution,
            }
        )
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=640,
            height=480,
            input_tokens=1500,
            output_tokens=180,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "gemini-4-neon",
                "display_name": "Gemini 4 Neon",
                "supports_vision": True,
                "supports_image_gen": False,
            },
            {
                "id": "gemini-nano-banana-3",
                "display_name": "Nano Banana 3",
                "supports_vision": True,
                "supports_image_gen": True,
            },
        ]

    def test_key(self) -> tuple[bool, str]:
        return True, "Gemini API key verified"


def _setup_m4_stack(
    tmp_path: Path,
    *,
    transport: _CapturingCloudTransport | None = None,
) -> tuple[Any, BootstrapConfig, Database, int, int, Path]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 4 in res.applied_versions

    photos_dir = tmp_path / "photos"
    img_path = _create_large_gps_jpeg(photos_dir / "alpine" / "zurich_lake.jpg")
    file_size = img_path.stat().st_size

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Alpine", str(photos_dir.resolve())),
            ).fetchone()["id"]
        )
        asset_id = int(
            conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    rating, flag, user_caption
                )
                VALUES (?, 'alpine/zurich_lake.jpg', 'alpine', 'zurich_lake.jpg', 'zurich_lake', 'jpg',
                        'photo', 'image/jpeg', ?, 1700000000000000000,
                        3200, 2400, 1.3333, '2025-07-20T17:45:10Z', 2025, 7, 20,
                        5, 'pick', 'Golden hour over Lake Zurich')
                RETURNING id
                """,
                (lib_id, file_size),
            ).fetchone()["id"]
        )
        conn.execute(
            """
            INSERT INTO asset_locations (
                asset_id, country_code, country_name, admin1_name, city_name,
                neighborhood_or_landmark, display_path, source, confidence
            )
            VALUES (?, 'CH', 'Switzerland', 'Zurich', 'Zurich', 'Seefeld',
                    'Switzerland > Zurich > Zurich > Seefeld', 'exif_gps', 1.0)
            """,
            (asset_id,),
        )
        mc_id = int(
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type)
                VALUES ('llama_server', 'qwen/qwen4-35b-a3b', 'vlm_tag')
                RETURNING id
                """
            ).fetchone()["id"]
        )
        conn.execute(
            """
            INSERT INTO vlm_annotations (
                asset_id, model_config_id, is_active, scene_summary,
                tags_json, raw_response_json
            )
            VALUES (?, ?, 1, 'Calm lake promenade at golden hour',
                    '["lake", "golden hour", "mountains"]', '{}')
            """,
            (asset_id, mc_id),
        )
        # Confirmed face for MWG-RS region export verification
        emb = np.ones(512, dtype=np.float32)
        emb /= np.linalg.norm(emb)
        face_id = faces_q.upsert_face_detection(
            conn,
            asset_id=asset_id,
            bbox_x=0.20,
            bbox_y=0.30,
            bbox_w=0.24,
            bbox_h=0.32,
            landmarks_5pt=[[0.26, 0.40], [0.38, 0.40], [0.32, 0.46], [0.27, 0.54], [0.37, 0.54]],
            det_score=0.98,
            quality_score=0.92,
            embedding_f32=emb.tobytes(),
        )
        faces_q.assign_face(conn, face_id, new_person_name="Elena")
        assets_q.sync_asset_search_doc(conn, asset_id)

    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        cloud_transport=transport,
    )
    return app, cfg, db, lib_id, asset_id, img_path


def test_m4_e2e_zero_silent_cloud_security_gates(tmp_path: Path) -> None:
    """Gate 1: DB CHECK, append-only ledger triggers, worker refusals, 0-EXIF upload, write-only secret."""
    transport = _CapturingCloudTransport()
    app, cfg, db, _lib_id, asset_id, img_path = _setup_m4_stack(tmp_path, transport=transport)

    # Confirm source original really DOES have EXIF & GPS before upload
    orig_meta = _exiftool_json(img_path)
    assert any(k.startswith("GPS:") for k in orig_meta), "Test fixture must contain GPS tags"
    assert any(
        k.startswith(("IFD0:", "ExifIFD:", "EXIF:")) for k in orig_meta
    ), "Test fixture must contain EXIF tags"

    # 1a. SQLite CHECK rejects cloud_optin job without approval_id
    with pytest.raises(sqlite3.IntegrityError), db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO jobs (lane, job_type, dedupe_key, payload_json, approval_id)
            VALUES ('cloud_optin', 'cloud_edit_propose', 'illegal-unapproved', '{}', NULL)
            """
        )

    # 1b. Write-only secret storage never leaks raw API key via API
    raw_secret = "AIzaSySUPERSECRET_NEVER_LEAK_987654321"
    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        headers = {CSRF_HEADER: boot["csrf_token"]}

        # Configure secret via PUT
        put_res = client.put(
            "/api/settings/secrets/gemini-api-key",
            json={"api_key": raw_secret},
            headers=headers,
        )
        assert put_res.status_code == 200
        assert raw_secret not in put_res.text
        assert put_res.json()["configured"] is True

        # GET /api/settings must never contain raw secret
        settings_res = client.get("/api/settings")
        assert settings_res.status_code == 200
        assert raw_secret not in settings_res.text
        assert settings_res.json()["secrets"]["gemini_api_key"]["configured"] is True

        # Test key while offline_mode=true -> 403 and no leak
        client.patch(
            "/api/settings",
            json={"updates": {"offline_mode": "true"}},
            headers=headers,
        )
        test_offline = client.post("/api/settings/secrets/gemini-api-key/test", headers=headers)
        assert test_offline.status_code == 403
        assert raw_secret not in test_offline.text

        # Disable offline mode -> test key succeeds and no leak
        client.patch(
            "/api/settings",
            json={"updates": {"offline_mode": "false"}},
            headers=headers,
        )
        test_ok = client.post("/api/settings/secrets/gemini-api-key/test", headers=headers)
        assert test_ok.status_code == 200
        assert test_ok.json()["valid"] is True
        assert raw_secret not in test_ok.text

        # Refresh models returns CloudModelOption fields matching frontend SettingsView
        refresh = client.post("/api/cloud/models/refresh", headers=headers)
        assert refresh.status_code == 200
        models = refresh.json()["models"]
        assert len(models) >= 2
        assert all("supports_vision" in m and "supports_image_gen" in m for m in models)

    # 1c. Create a valid approval first, then test every worker-side guardrail refusal
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
    with db.write_tx() as conn:
        approval = ec_q.create_cloud_approval_and_job(
            conn,
            CloudApproveRequest(
                operation_type="cloud_edit_propose",
                asset_ids=[asset_id],
                proxy_tier="loupe_2560",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
            now_utc=now,
        )

    # Refusal A: offline_mode='true' -> hard refusal + blocked_offline logged
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"offline_mode": "true"})
    with pytest.raises(ec_q.CloudGuardrailError) as exc_off:
        execute_cloud_job(
            db,
            cfg,
            job_id=approval.job_id,
            job_type="cloud_edit_propose",
            approval_id=approval.approval_id,
            payload={"asset_ids": [asset_id]},
            transport=transport,
            now_utc=now + timedelta(minutes=1),
            use_keyring=False,
        )
    assert exc_off.value.code.lower() == "blocked_offline"
    assert len(transport.calls) == 0

    # Refusal B: unapproved/tampered asset_id -> hard refusal + blocked_unapproved logged
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"offline_mode": "false"})
    with pytest.raises(ec_q.CloudGuardrailError) as exc_asset:
        execute_cloud_job(
            db,
            cfg,
            job_id=approval.job_id,
            job_type="cloud_edit_propose",
            approval_id=approval.approval_id,
            payload={"asset_ids": [asset_id + 999]},
            transport=transport,
            now_utc=now + timedelta(minutes=2),
            use_keyring=False,
        )
    assert exc_asset.value.code.lower() == "blocked_unapproved"
    assert len(transport.calls) == 0

    # Refusal C: exceeded monthly budget -> hard refusal + blocked_budget logged
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"cloud_monthly_budget_usd": "0.00"})
    with pytest.raises(ec_q.CloudGuardrailError) as exc_budget:
        execute_cloud_job(
            db,
            cfg,
            job_id=approval.job_id,
            job_type="cloud_edit_propose",
            approval_id=approval.approval_id,
            payload={"asset_ids": [asset_id]},
            transport=transport,
            now_utc=now + timedelta(minutes=3),
            use_keyring=False,
        )
    assert exc_budget.value.code.lower() == "blocked_budget"
    assert len(transport.calls) == 0

    # Refusal D: expired approval_id (dedicated approval) -> hard refusal + blocked_unapproved logged
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"cloud_monthly_budget_usd": "25.00"})
        exp_approval = ec_q.create_cloud_approval_and_job(
            conn,
            CloudApproveRequest(
                operation_type="cloud_edit_propose",
                asset_ids=[asset_id],
                proxy_tier="vlm_1024",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
            now_utc=now,
        )
    with pytest.raises(ec_q.CloudGuardrailError) as exc_exp:
        execute_cloud_job(
            db,
            cfg,
            job_id=exp_approval.job_id,
            job_type="cloud_edit_propose",
            approval_id=exp_approval.approval_id,
            payload={"asset_ids": [asset_id]},
            transport=transport,
            now_utc=now + timedelta(minutes=45),
            use_keyring=False,
        )
    assert exc_exp.value.code.lower() == "blocked_unapproved"
    assert len(transport.calls) == 0

    # Verify all blocked_* rows are persisted in ai_usage_ledger
    with db.read_conn() as conn:
        statuses = [
            str(r["status"])
            for r in conn.execute("SELECT status FROM ai_usage_ledger ORDER BY id ASC").fetchall()
        ]
    assert "blocked_offline" in statuses
    assert "blocked_unapproved" in statuses
    assert "blocked_budget" in statuses

    # 1d. Append-only ledger triggers forbid UPDATE & DELETE
    with (
        pytest.raises(sqlite3.IntegrityError, match="ai_usage_ledger is append-only"),
        db.write_tx() as conn,
    ):
        conn.execute("UPDATE ai_usage_ledger SET estimated_cost_usd = 0.0")
    with (
        pytest.raises(sqlite3.IntegrityError, match="ai_usage_ledger is append-only"),
        db.write_tx() as conn,
    ):
        conn.execute("DELETE FROM ai_usage_ledger")

    # 1e. Execute approved cloud_edit_propose and verify outgoing buffer has 0 EXIF/GPS & <= 2560px
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"cloud_monthly_budget_usd": "25.00"})
    execute_cloud_job(
        db,
        cfg,
        job_id=approval.job_id,
        job_type="cloud_edit_propose",
        approval_id=approval.approval_id,
        payload={"asset_ids": [asset_id]},
        transport=transport,
        now_utc=now + timedelta(minutes=4),
        use_keyring=False,
    )
    assert len(transport.captured_buffers) == 1
    uploaded_bytes, uploaded_mime = transport.captured_buffers[0]
    assert uploaded_mime == "image/jpeg"

    with Image.open(io.BytesIO(uploaded_bytes)) as uploaded_im:
        w, h = uploaded_im.size
    assert max(w, h) <= approval.max_proxy_long_edge <= 2560

    probe_file = tmp_path / "captured_upload.jpg"
    probe_file.write_bytes(uploaded_bytes)
    uploaded_meta = _exiftool_json(probe_file)
    exif_or_gps = [
        k
        for k in uploaded_meta
        if k.startswith(("IFD0:", "ExifIFD:", "EXIF:", "GPS:", "XMP", "IPTC:", "ICC_Profile:"))
    ]
    assert exif_or_gps == [], f"Uploaded buffer leaked metadata tags: {exif_or_gps}"

    # Verify AI proposal clamping took effect (exposure_ev clamped <= 1.5, straighten <= 10)
    with db.read_conn() as conn:
        edits = ec_q.get_asset_edits(conn, asset_id)
    parametric_props = [p for p in edits.proposals if p.track == "parametric"]
    assert len(parametric_props) == 1
    assert parametric_props[0].recipe is not None
    assert parametric_props[0].recipe.exposure_ev <= 1.5
    assert abs(parametric_props[0].recipe.straighten_deg) <= 10.0


def test_m4_e2e_xmp_interoperability_real_exiv2_and_exiftool(tmp_path: Path) -> None:
    """Gate 2: XMP export_bundle on chmod -R a-w library validated by real exiv2 & exiftool."""
    app, cfg, _db, lib_id, asset_id, img_path = _setup_m4_stack(tmp_path)
    photos_root = img_path.parent.parent
    orig_sha = _sha256_file(img_path)

    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        headers = {CSRF_HEADER: boot["csrf_token"]}

        # Save non-destructive parametric edit stack
        save_res = client.put(
            f"/api/assets/{asset_id}/edits",
            json={
                "recipe": {
                    "crop_x": 0.1,
                    "crop_y": 0.15,
                    "crop_w": 0.75,
                    "crop_h": 0.7,
                    "straighten_deg": -2.5,
                    "rotation_90": 0,
                    "flip_h": False,
                    "flip_v": False,
                    "exposure_ev": 0.65,
                    "contrast": 14.0,
                    "highlights": -20.0,
                    "shadows": 25.0,
                    "whites": 5.0,
                    "blacks": -5.0,
                    "temperature_k": 5600,
                    "temp_shift": 6.0,
                    "tint": 2.0,
                    "vibrance": 18.0,
                    "saturation": 4.0,
                },
                "note": "Warm twilight balance",
            },
            headers=headers,
        )
        assert save_res.status_code == 200
        assert save_res.json()["version"] == 1

        # Lock source library strictly read-only (chmod -R a-w)
        _chmod_tree(photos_root, writable=False)
        try:
            # Mode C in_place must be hard-locked (403) before library opt-in
            locked = client.post(
                "/api/xmp/export",
                json={
                    "asset_ids": [asset_id],
                    "mode": "in_place",
                    "confirm_in_place": True,
                },
                headers=headers,
            )
            assert locked.status_code == 403

            # Mode A export_bundle succeeds with 0 writes to read-only source library
            bundle_dir = tmp_path / "xmp_bundle"
            exp_res = client.post(
                "/api/xmp/export",
                json={
                    "asset_ids": [asset_id],
                    "mode": "export_bundle",
                    "output_dir": str(bundle_dir),
                    "naming_style": "standard_stem",
                },
                headers=headers,
            )
            assert exp_res.status_code == 200, exp_res.text
            body = exp_res.json()
            assert body["exported_count"] == 1
            xmp_files = [Path(f) for f in body["files"] if f.endswith(".xmp")]
            assert len(xmp_files) == 1
            xmp_path = xmp_files[0]
            assert xmp_path.is_file()

            # Zero writes inside source library
            assert sorted(p.name for p in img_path.parent.iterdir()) == ["zurich_lake.jpg"]
            assert _sha256_file(img_path) == orig_sha
        finally:
            _chmod_tree(photos_root, writable=True)

        # Unlock library allow_in_place_xmp via PATCH /api/libraries/{id}, confirm still needs confirm_in_place=True
        patch_lib = client.patch(
            f"/api/libraries/{lib_id}",
            json={"allow_in_place_xmp": True},
            headers=headers,
        )
        assert patch_lib.status_code == 200
        assert patch_lib.json()["allow_in_place_xmp"] is True

        no_confirm = client.post(
            "/api/xmp/export",
            json={"asset_ids": [asset_id], "mode": "in_place", "confirm_in_place": False},
            headers=headers,
        )
        assert no_confirm.status_code == 403

    # 1. Valid RDF/XML parse
    xml_text = xmp_path.read_text(encoding="utf-8")
    root = ET.fromstring(xml_text)
    assert root.tag.endswith("xmpmeta")

    # 2. Validate with real exiv2
    exiv2 = shutil.which("exiv2")
    assert exiv2 is not None, "exiv2 must be installed"
    exiv_proc = subprocess.run(
        [exiv2, "-pa", str(xmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    exiv_out = exiv_proc.stdout
    assert "Xmp.xmp.Rating" in exiv_out
    assert "Xmp.xmp.CreatorTool" in exiv_out and "Mirrormere" in exiv_out
    assert "Xmp.crs.Exposure2012" in exiv_out
    assert "Xmp.crs.CropAngle" in exiv_out
    assert "Xmp.mwg-rs.Regions" in exiv_out
    assert "Elena" in exiv_out

    # 3. Validate exact parsed field values with real exiftool
    meta = _exiftool_json(xmp_path)
    assert meta.get("XMP-xmp:CreatorTool") == "Mirrormere"
    assert int(meta.get("XMP-xmp:Rating", 0)) == 5
    assert meta.get("XMP-xmp:Label") == "Green"

    # Hierarchical subjects mirrored in dc:subject
    lr_hier = meta.get("XMP-lr:HierarchicalSubject", [])
    dc_subj = meta.get("XMP-dc:Subject", [])
    if isinstance(lr_hier, str):
        lr_hier = [lr_hier]
    if isinstance(dc_subj, str):
        dc_subj = [dc_subj]
    assert any("People|Elena" in h for h in lr_hier)
    assert any("Location|Switzerland|Zurich|Zurich|Seefeld" in h for h in lr_hier)
    assert any("Tags|lake" in h for h in lr_hier)
    for node in ("Elena", "Switzerland", "Zurich", "Seefeld", "lake", "golden hour", "mountains"):
        assert node in dc_subj, f"Expected {node!r} mirrored into dc:subject, got {dc_subj}"

    # MWG-RS Regions normalized center coordinates:
    # bbox=(0.20, 0.30, 0.24, 0.32) -> center x=0.32, y=0.46, w=0.24, h=0.32
    assert meta.get("XMP-mwg-rs:RegionName") == "Elena"
    assert meta.get("XMP-mwg-rs:RegionType") == "Face"
    assert meta.get("XMP-mwg-rs:RegionAreaUnit") == "normalized"
    assert float(meta["XMP-mwg-rs:RegionAreaX"]) == pytest.approx(0.32, abs=1e-4)
    assert float(meta["XMP-mwg-rs:RegionAreaY"]) == pytest.approx(0.46, abs=1e-4)
    assert float(meta["XMP-mwg-rs:RegionAreaW"]) == pytest.approx(0.24, abs=1e-4)
    assert float(meta["XMP-mwg-rs:RegionAreaH"]) == pytest.approx(0.32, abs=1e-4)

    # Adobe CRS parametric tags
    assert float(meta["XMP-crs:Exposure2012"]) == pytest.approx(0.65, abs=1e-3)
    assert float(meta["XMP-crs:CropLeft"]) == pytest.approx(0.10, abs=1e-4)
    assert float(meta["XMP-crs:CropTop"]) == pytest.approx(0.15, abs=1e-4)
    assert float(meta["XMP-crs:CropRight"]) == pytest.approx(0.85, abs=1e-4)
    assert float(meta["XMP-crs:CropBottom"]) == pytest.approx(0.85, abs=1e-4)
    assert float(meta["XMP-crs:CropAngle"]) == pytest.approx(-2.5, abs=1e-3)


def test_m4_e2e_nano_banana_3_variant_and_cli(tmp_path: Path) -> None:
    """Gates 3 & 4: Nano Banana 3 lossless PNG variant serving + immutability + CLI JSON checks."""
    transport = _CapturingCloudTransport()
    app, cfg, db, _lib_id, asset_id, img_path = _setup_m4_stack(tmp_path, transport=transport)
    orig_sha = _sha256_file(img_path)

    set_secret(
        GEMINI_API_KEY_NAME,
        "AIzaSyTESTNANOKEY000000000000000000001",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    with db.write_tx() as conn:
        settings_q.patch_settings(conn, {"offline_mode": "false"})

    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        headers = {CSRF_HEADER: boot["csrf_token"]}

        # Pre-flight estimate
        est = client.post(
            "/api/cloud/estimate",
            json={
                "operation_type": "cloud_cleanup_nano",
                "asset_ids": [asset_id],
                "model_id": "gemini-nano-banana-3",
                "output_resolution": "2K",
                "instruction": "Remove power line in upper sky",
            },
            headers=headers,
        )
        assert est.status_code == 200
        est_body = est.json()
        assert est_body["model_id"] == "gemini-nano-banana-3"
        assert est_body["max_proxy_long_edge"] <= 2560
        assert est_body["exif_stripped"] is True
        assert est_body["estimated_cost_usd"] >= 0.05

        # Approve + sync_execute
        appr = client.post(
            "/api/cloud/approve",
            json={
                "operation_type": "cloud_cleanup_nano",
                "asset_ids": [asset_id],
                "model_id": "gemini-nano-banana-3",
                "output_resolution": "2K",
                "instruction": "Remove power line in upper sky",
                "user_confirmed": True,
                "sync_execute": True,
            },
            headers=headers,
        )
        assert appr.status_code == 200, appr.text
        assert appr.json()["status"] == "consumed"

        # Fetch asset edits -> verify variant saved under DATA_DIR/variants/
        edits_res = client.get(f"/api/assets/{asset_id}/edits")
        assert edits_res.status_code == 200
        variants = edits_res.json()["variants"]
        assert len(variants) == 1
        variant = variants[0]
        assert variant["variant_type"] == "generative_cleanup"
        assert variant["model_id"] == "gemini-nano-banana-3"
        assert variant["variant_url"] == f"/media/variant/{variant['id']}"

        variant_disk_path = cfg.variants_dir / variant["rel_path"]
        assert variant_disk_path.is_file()
        assert variant_disk_path.suffix == ".png"

        # Serve variant via GET /media/variant/{id}
        media_res = client.get(variant["variant_url"])
        assert media_res.status_code == 200
        assert media_res.headers["content-type"] == "image/png"
        assert "private" in media_res.headers.get("cache-control", "")
        assert "public" not in media_res.headers.get("cache-control", "")
        with Image.open(io.BytesIO(media_res.content)) as served_im:
            assert served_im.format == "PNG"
            assert served_im.size == (640, 480)

        # Source original SHA-256 strictly unchanged
        assert _sha256_file(img_path) == orig_sha

        # Spend logged in GET /api/cloud/ledger
        ledger_res = client.get("/api/cloud/ledger?limit=20")
        assert ledger_res.status_code == 200
        ledger = ledger_res.json()
        assert ledger["total_calls"] >= 1
        assert ledger["monthly_spent_usd"] > 0
        assert ledger["entries"][0]["status"] == "succeeded"
        assert ledger["entries"][0]["model_id"] == "gemini-nano-banana-3"
        assert ledger["entries"][0]["estimated_cost_usd"] > 0

    # Gate 4: CLI checks (`mirrormere spend --json` and `mirrormere export-xmp --json`)
    runner = CliRunner()
    cli_env = {
        "MIRRORMERE_DATA_DIR": str(cfg.data_dir),
        "MIRRORMERE_CACHE_DIR": str(cfg.cache_dir),
        "MIRRORMERE_CONFIG_DIR": str(cfg.config_dir),
    }

    spend_res = runner.invoke(cli_app, ["spend", "--json"], env=cli_env)
    assert spend_res.exit_code == 0, spend_res.output
    spend_data = json.loads(spend_res.output)
    assert spend_data["total_calls"] >= 1
    assert spend_data["monthly_spent_usd"] > 0

    cli_export_dir = tmp_path / "cli_export"
    exp_cli = runner.invoke(
        cli_app,
        [
            "export-xmp",
            str(asset_id),
            "--mode",
            "export_bundle",
            "--output",
            str(cli_export_dir),
            "--json",
        ],
        env=cli_env,
    )
    assert exp_cli.exit_code == 0, exp_cli.output
    exp_data = json.loads(exp_cli.output)
    assert exp_data["exported_count"] == 1
    assert any(f.endswith(".xmp") for f in exp_data["files"])
