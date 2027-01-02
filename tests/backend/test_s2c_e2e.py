"""Sprint 2C End-to-End Integration & Verification Gates:

- Gate 1 (Likeness NB3 + Briefing):
  POST /api/cloud/estimate returns age-matched likeness_references;
  POST /api/cloud/approve (sync_execute=true) attaches 0-EXIF reference face crops to
  mocked CloudTransport, saves lossless PNG variant with reference_face_ids & is_ai_generated=True,
  XMP export includes DigitalSourceType=trainedAlgorithmicMedia, and
  GET /api/briefing returns local burst keepers & archival rescue candidates with zero cloud calls.
- Gate 2 (Personal Taste):
  After saving 3+ asset_edit_stacks via PUT /api/assets/{id}/edits,
  GET /api/taste/profile reports ready=True and
  POST /api/assets/{id}/taste/predict honors locked_sliders verbatim.
- Gate 3 (Pets Re-ID):
  POST /api/assets/{id}/pets/detect creates entity_type='pet',
  GET /api/people?entity_type=pet isolates pets from people cleanly, 0 MiB VRAM (CPU-only ORT).
- Gate 4 (Syncthing Inbox, Encrypted Gallery & Tailscale Auth):
  is_inbox skips .syncthing.*.tmp & unsettled files;
  POST /api/collections/{id}/export-gallery with password produces AES-256-GCM encrypted
  standalone index.html with zero plaintext caption/image leakage and zero mutations on
  chmod -R a-w source library;
  Tailscale bearer auth returns 401 without token and 200 with valid token;
  mirrormere token --json & mirrormere export-gallery --json pass cleanly.

Zero hardcoded user paths; all test artifacts live strictly inside pytest tmp_path.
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

import numpy as np
import onnxruntime as ort
import pytest
from cryptography.exceptions import InvalidTag
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational
from typer.testing import CliRunner

from mirrormere import cli
from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import visual_search as vs_q
from mirrormere.models import ParametricRecipe
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse
from mirrormere.worker.handlers.gallery_exporter import (
    decrypt_gallery_binary,
    decrypt_gallery_envelope,
    derive_gallery_key,
)
from mirrormere.worker.handlers.pets import DetectedPet
from mirrormere.worker.handlers.proxies import generate_proxies_for_asset
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.handlers.xmp_exporter import IPTC_TRAINED_ALGORITHMIC_MEDIA

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(65_536):
            h.update(chunk)
    return h.hexdigest()


def _chmod_tree_ro(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            os.chmod(Path(dirpath) / fn, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        os.chmod(
            dirpath,
            stat.S_IRUSR
            | stat.S_IXUSR
            | stat.S_IRGRP
            | stat.S_IXGRP
            | stat.S_IROTH
            | stat.S_IXOTH,
        )


def _chmod_tree_rw(root: Path) -> None:
    for dirpath, _dirnames, _filenames in os.walk(root):
        os.chmod(dirpath, 0o755)
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            os.chmod(Path(dirpath) / fn, 0o644)


def _create_exif_gps_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (1200, 900),
    color: tuple[int, int, int] = (60, 115, 170),
    accent: tuple[int, int, int] = (230, 175, 115),
    dt_original: str = "2024:07:15 16:30:00",
    camera_make: str = "Sony",
    camera_model: str = "ILCE-7M4",
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([32, 32, size[0] - 32, size[1] - 32], outline=(245, 225, 140), width=6)
    draw.ellipse(
        [size[0] // 3, size[1] // 4, (size[0] * 2) // 3, (size[1] * 3) // 4],
        fill=accent,
    )

    exif = Image.Exif()
    exif[0x010F] = camera_make
    exif[0x0110] = camera_model
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = dt_original
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (IFDRational(47, 1), IFDRational(36, 1), IFDRational(2250, 100))
    gps_ifd[3] = "W"
    gps_ifd[4] = (IFDRational(122, 1), IFDRational(19, 1), IFDRational(5520, 100))

    img.save(path, format="JPEG", quality=92, exif=exif.tobytes())
    return path


def _make_png_bytes(size: tuple[int, int] = (960, 720)) -> bytes:
    img = Image.new("RGB", size, color=(70, 150, 125))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(255, 255, 255), width=6)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _unit_vec(axis: int, dim: int = 512) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    vec[axis % dim] = 1.0
    return vec


def _exiftool_json(path: Path) -> dict[str, Any]:
    exiftool = shutil.which("exiftool")
    assert exiftool is not None, "exiftool must be installed for Sprint 2C E2E verification"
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
        assert not low.startswith(("exif", "ifd0:", "ifd1:")), f"EXIF leaked: {key}={meta[key]}"
        assert "gps" not in low, f"GPS leaked: {key}={meta[key]}"
        assert not low.startswith("xmp"), f"XMP leaked: {key}={meta[key]}"
        assert not low.startswith("iptc"), f"IPTC leaked: {key}={meta[key]}"


def _make_stack(
    tmp_path: Path,
    *,
    cloud_transport: Any = None,
    pet_engine: Any = None,
    bearer_token: str | None = None,
    static_dir: Path | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 9 in res.applied_versions
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        cloud_transport=cloud_transport,
        pet_engine=pet_engine,
        bearer_token=bearer_token,
        static_dir=static_dir,
    )
    return app, cfg, db


class _E2ECloudTransport:
    """Mock CloudTransport capturing all calls, reference crops, and prompts."""

    def __init__(self) -> None:
        self.png_bytes = _make_png_bytes((960, 720))
        self.cleanup_calls: list[dict[str, Any]] = []
        self.synthesis_calls: list[dict[str, Any]] = []
        self.json_calls: list[dict[str, Any]] = []

    @property
    def total_calls(self) -> int:
        return len(self.cleanup_calls) + len(self.synthesis_calls) + len(self.json_calls)

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.json_calls.append({"model_id": model_id, "prompt": prompt, "images": len(images)})
        return CloudJsonResponse(data={}, input_tokens=100, output_tokens=50, http_status=200)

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
            width=960,
            height=720,
            input_tokens=1600,
            output_tokens=220,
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
            width=960,
            height=720,
            input_tokens=2400,
            output_tokens=240,
            image_tokens=1024,
            http_status=200,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [{"id": "gemini-nano-banana-3", "display_name": "Nano Banana 3"}]

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


# ---------------------------------------------------------------------------
# Gate 1: Likeness-Grounded Nano Banana 3, XMP AI Provenance & Local Briefing
# ---------------------------------------------------------------------------


def test_s2c_e2e_gate1_likeness_nb3_xmp_provenance_and_local_briefing(tmp_path: Path) -> None:
    transport = _E2ECloudTransport()
    app, cfg, db = _make_stack(tmp_path, cloud_transport=transport)

    lib_root = tmp_path / "studio_library"
    # Archival target (2011 low-res favorite with faces)
    _create_exif_gps_jpeg(
        lib_root / "archival_2011_target.jpg",
        size=(1024, 768),
        dt_original="2011:06:12 14:20:00",
    )
    # Age-matched sharp reference photo from 2012 (within +-3 years of 2011)
    _create_exif_gps_jpeg(
        lib_root / "ref_2012_age_matched.jpg",
        size=(1200, 900),
        dt_original="2012:04:08 11:10:00",
    )
    # Distant-era reference photo from 2025 (14 years away)
    _create_exif_gps_jpeg(
        lib_root / "ref_2025_distant_era.jpg",
        size=(1200, 900),
        dt_original="2025:08:19 18:00:00",
    )
    # Recent burst frames
    _create_exif_gps_jpeg(
        lib_root / "burst_keeper.jpg",
        size=(1200, 900),
        dt_original="2026:06:01 10:00:00",
    )
    _create_exif_gps_jpeg(
        lib_root / "burst_second.jpg",
        size=(1200, 900),
        dt_original="2026:06:01 10:00:01",
    )

    set_secret(
        GEMINI_API_KEY_NAME,
        "AIzaSyE2ETestKeySprint2C000000000000001",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        # Disable offline mode so opt-in cloud approval is allowed
        patch_s = client.patch(
            "/api/settings",
            headers={CSRF_HEADER: csrf},
            json={"updates": {"offline_mode": "false", "xmp_ai_provenance": "true"}},
        )
        assert patch_s.status_code == 200

        # Register library via API & reconcile
        lib_resp = client.post(
            "/api/libraries",
            headers={CSRF_HEADER: csrf},
            json={"name": "Archive", "root_path": str(lib_root)},
        )
        assert lib_resp.status_code == 201
        lib_id = lib_resp.json()["id"]

        summary = reconcile_library(db, lib_id, enqueue_downstream=False)
        assert summary.files_added == 5

        with db.read_conn() as rconn:
            by_fn = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }
        target_id = by_fn["archival_2011_target.jpg"]
        ref_2012_id = by_fn["ref_2012_age_matched.jpg"]
        ref_2025_id = by_fn["ref_2025_distant_era.jpg"]
        burst_keeper_id = by_fn["burst_keeper.jpg"]
        burst_second_id = by_fn["burst_second.jpg"]

        # Populate capture years, archival rescue rating, burst group, and confirmed person faces
        p_vec = _unit_vec(5).tobytes()
        with db.write_tx() as wconn:
            wconn.execute(
                "UPDATE assets SET captured_at_utc = '2011-06-12T14:20:00.000Z', captured_year = 2011, "
                "captured_month = 6, captured_day = 12, width = 1024, height = 768, rating = 5, has_faces = 1 "
                "WHERE id = ?",
                (target_id,),
            )
            wconn.execute(
                "UPDATE assets SET captured_at_utc = '2012-04-08T11:10:00.000Z', captured_year = 2012, "
                "captured_month = 4, captured_day = 8, has_faces = 1 WHERE id = ?",
                (ref_2012_id,),
            )
            wconn.execute(
                "UPDATE assets SET captured_at_utc = '2025-08-19T18:00:00.000Z', captured_year = 2025, "
                "captured_month = 8, captured_day = 19, has_faces = 1 WHERE id = ?",
                (ref_2025_id,),
            )
            wconn.execute(
                "UPDATE assets SET captured_at_utc = '2026-06-01T10:00:00.000Z', captured_year = 2026, "
                "rating = 4, flag = 'pick' WHERE id = ?",
                (burst_keeper_id,),
            )
            bg = wconn.execute(
                """
                INSERT INTO burst_groups (
                    library_id, representative_asset_id, best_asset_id,
                    started_at_utc, ended_at_utc, frame_count
                )
                VALUES (?, ?, ?, '2026-06-01T10:00:00.000Z', '2026-06-01T10:00:01.000Z', 2)
                RETURNING id
                """,
                (lib_id, burst_keeper_id, burst_keeper_id),
            ).fetchone()
            wconn.execute(
                "UPDATE assets SET burst_group_id = ? WHERE id IN (?, ?)",
                (int(bg["id"]), burst_keeper_id, burst_second_id),
            )

            person = faces_q.create_person(wconn, "Clara", entity_type="person")
            fid_target = faces_q.upsert_face_detection(
                wconn,
                asset_id=target_id,
                bbox_x=0.30,
                bbox_y=0.22,
                bbox_w=0.32,
                bbox_h=0.40,
                landmarks_5pt=[[0.4, 0.3], [0.52, 0.3], [0.46, 0.4], [0.41, 0.5], [0.51, 0.5]],
                det_score=0.95,
                quality_score=0.78,
                embedding_f32=p_vec,
                eye_sharpness=40.0,
                ear_min=0.14,
                is_blinking=True,
                entity_type="person",
            )
            fid_2012 = faces_q.upsert_face_detection(
                wconn,
                asset_id=ref_2012_id,
                bbox_x=0.28,
                bbox_y=0.20,
                bbox_w=0.34,
                bbox_h=0.42,
                landmarks_5pt=[[0.39, 0.3], [0.52, 0.3], [0.45, 0.4], [0.4, 0.5], [0.5, 0.5]],
                det_score=0.98,
                quality_score=0.94,
                embedding_f32=p_vec,
                eye_sharpness=165.0,
                ear_min=0.33,
                is_blinking=False,
                entity_type="person",
            )
            fid_2025 = faces_q.upsert_face_detection(
                wconn,
                asset_id=ref_2025_id,
                bbox_x=0.28,
                bbox_y=0.20,
                bbox_w=0.34,
                bbox_h=0.42,
                landmarks_5pt=[[0.39, 0.3], [0.52, 0.3], [0.45, 0.4], [0.4, 0.5], [0.5, 0.5]],
                det_score=0.99,
                quality_score=0.98,
                embedding_f32=p_vec,
                eye_sharpness=220.0,
                ear_min=0.35,
                is_blinking=False,
                entity_type="person",
            )
            faces_q.assign_face(wconn, fid_target, person_id=person.id, entity_type="person")
            faces_q.assign_face(wconn, fid_2012, person_id=person.id, entity_type="person")
            faces_q.assign_face(wconn, fid_2025, person_id=person.id, entity_type="person")

        # 1. GET /api/briefing returns local burst keepers & archival rescue candidates with ZERO cloud calls
        briefing_resp = client.get("/api/briefing")
        assert briefing_resp.status_code == 200
        briefing = briefing_resp.json()
        assert transport.total_calls == 0
        assert any(a["id"] == burst_keeper_id for a in briefing["recent_burst_keepers"])
        assert any(a["id"] == target_id for a in briefing["archival_rescue_candidates"])

        # 2. POST /api/cloud/estimate returns age-matched likeness_references (2012 preferred first over 2025)
        est_resp = client.post(
            "/api/cloud/estimate",
            headers={CSRF_HEADER: csrf},
            json={
                "operation_type": "cloud_cleanup_nano",
                "asset_ids": [target_id],
                "instruction": "Restore clarity while preserving authentic faces",
                "attach_likeness_refs": True,
            },
        )
        assert est_resp.status_code == 200, est_resp.text
        est = est_resp.json()
        refs = est["likeness_references"]
        assert len(refs) >= 1
        assert refs[0]["face_id"] == fid_2012
        assert refs[0]["captured_year"] == 2012
        assert refs[0]["person_name"] == "Clara"
        assert transport.total_calls == 0  # estimate is 100% local

        # 3. POST /api/cloud/approve (sync_execute=true) attaches 0-EXIF reference crops & saves lossless PNG variant
        approve_resp = client.post(
            "/api/cloud/approve",
            headers={CSRF_HEADER: csrf},
            json={
                "operation_type": "cloud_cleanup_nano",
                "asset_ids": [target_id],
                "instruction": "Restore clarity while preserving authentic faces",
                "attach_likeness_refs": True,
                "reference_face_ids": [fid_2012],
                "user_confirmed": True,
                "sync_execute": True,
            },
        )
        assert approve_resp.status_code == 200, approve_resp.text
        approved = approve_resp.json()
        assert approved["status"] == "consumed"
        assert approved["variant_id"] is not None
        assert approved["variant_url"] == f"/media/variant/{approved['variant_id']}"

        assert len(transport.cleanup_calls) == 1
        call = transport.cleanup_calls[0]
        assert len(call["reference_images"]) == 1
        assert "Identity-lock" in call["instruction"]
        _assert_zero_exif_and_gps(call["image"][0], tmp_path, "gate1_target_upload.jpg")
        _assert_zero_exif_and_gps(call["reference_images"][0][0], tmp_path, "gate1_ref_crop.jpg")

        # Verify variant persisted with reference_face_ids & is_ai_generated=True + served as lossless PNG
        edits_resp = client.get(f"/api/assets/{target_id}/edits")
        assert edits_resp.status_code == 200
        variants = edits_resp.json()["variants"]
        assert len(variants) == 1
        assert variants[0]["is_ai_generated"] is True
        assert variants[0]["reference_face_ids"] == [fid_2012]

        var_media = client.get(approved["variant_url"])
        assert var_media.status_code == 200
        assert var_media.headers["content-type"].startswith("image/png")
        assert var_media.content[:8] == b"\x89PNG\r\n\x1a\n"

        # 4. XMP export includes iptcExt:DigitalSourceType=trainedAlgorithmicMedia
        xmp_out_dir = tmp_path / "xmp_exports"
        xmp_resp = client.post(
            "/api/xmp/export",
            headers={CSRF_HEADER: csrf},
            json={
                "asset_ids": [target_id],
                "mode": "sidecar_tree",
                "output_dir": str(xmp_out_dir),
            },
        )
        assert xmp_resp.status_code == 200, xmp_resp.text
        xmp_data = xmp_resp.json()
        assert xmp_data["exported_count"] == 1
        xmp_path = Path(xmp_data["files"][0])
        xmp_text = xmp_path.read_text(encoding="utf-8")
        assert "iptcExt:DigitalSourceType" in xmp_text
        assert IPTC_TRAINED_ALGORITHMIC_MEDIA in xmp_text

        xmp_meta = _exiftool_json(xmp_path)
        assert any(
            "trainedAlgorithmicMedia" in str(v)
            for k, v in xmp_meta.items()
            if "digitalsourcetype" in k.lower()
        )

        # Re-check /api/briefing still makes zero additional cloud calls
        calls_before = transport.total_calls
        assert client.get("/api/briefing").status_code == 200
        assert transport.total_calls == calls_before

    db.close()


# ---------------------------------------------------------------------------
# Gate 2: Personal Taste Profile & Locked Sliders Prediction
# ---------------------------------------------------------------------------


def test_s2c_e2e_gate2_personal_taste_profile_and_locked_sliders(tmp_path: Path) -> None:
    app, cfg, db = _make_stack(tmp_path)
    lib_root = tmp_path / "taste_photos"
    for name, color in (
        ("edit_a.jpg", (205, 198, 185)),
        ("edit_b.jpg", (212, 204, 190)),
        ("edit_c.jpg", (200, 192, 180)),
        ("target_new.jpg", (210, 202, 188)),
    ):
        _create_exif_gps_jpeg(lib_root / name, size=(640, 480), color=color)

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        # Not ready before 3 edits
        prof0 = client.get("/api/taste/profile").json()
        assert prof0["ready"] is False
        assert prof0["edit_count"] == 0

        lib_id = client.post(
            "/api/libraries",
            headers={CSRF_HEADER: csrf},
            json={"name": "TasteLib", "root_path": str(lib_root)},
        ).json()["id"]
        assert reconcile_library(db, lib_id, enqueue_downstream=False).files_added == 4

        with db.read_conn() as rconn:
            by_fn = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }

        a1, a2, a3, tgt = (
            by_fn["edit_a.jpg"],
            by_fn["edit_b.jpg"],
            by_fn["edit_c.jpg"],
            by_fn["target_new.jpg"],
        )

        # Generate micro_320 proxies and visual embeddings
        vec_same = _unit_vec(11).tobytes()
        for aid in (a1, a2, a3, tgt):
            generate_proxies_for_asset(db, cfg, aid, tiers=("micro_320",))
            with db.write_tx() as wconn:
                vs_q.upsert_image_embedding(
                    wconn,
                    asset_id=aid,
                    model_id="Qdrant/clip-ViT-B-32-vision",
                    vector_bytes=vec_same,
                    captured_year=2024,
                    library_id=lib_id,
                )

        # Save 3 parametric edit stacks via REST API
        for aid, contrast_val, hl_val in ((a1, 12.0, -24.0), (a2, 14.0, -20.0), (a3, 16.0, -18.0)):
            recipe = ParametricRecipe(
                exposure_ev=0.25,
                contrast=contrast_val,
                highlights=hl_val,
                shadows=14.0,
                temp_shift=8.0,
                vibrance=9.0,
                lut_id="film_portra_subtle",
                lut_strength=0.5,
            )
            save_resp = client.put(
                f"/api/assets/{aid}/edits",
                headers={CSRF_HEADER: csrf},
                json={"recipe": recipe.model_dump(), "note": "personal look"},
            )
            assert save_resp.status_code == 200, save_resp.text

        # GET /api/taste/profile now reports ready=True
        prof_ready = client.get("/api/taste/profile")
        assert prof_ready.status_code == 200
        pdata = prof_ready.json()
        assert pdata["ready"] is True
        assert pdata["edit_count"] == 3
        assert pdata["median_recipe"] is not None
        assert pdata["median_recipe"]["contrast"] == pytest.approx(14.0)
        assert pdata["median_recipe"]["highlights"] == pytest.approx(-20.0)
        assert pdata["top_luts"][0]["lut_id"] == "film_portra_subtle"
        assert pdata["style_summary"]

        # POST /api/assets/{id}/taste/predict honors locked_sliders verbatim
        current = ParametricRecipe(
            exposure_ev=-0.65,
            temp_shift=-12.0,
            vibrance=0.0,
        )
        pred_resp = client.post(
            f"/api/assets/{tgt}/taste/predict",
            headers={CSRF_HEADER: csrf},
            json={
                "locked_sliders": ["exposure_ev", "temp_shift"],
                "current_recipe": current.model_dump(),
            },
        )
        assert pred_resp.status_code == 200, pred_resp.text
        pred = pred_resp.json()
        assert pred["asset_id"] == tgt
        assert pred["confidence"] > 0.5
        assert set(pred["reference_asset_ids"]).issubset({a1, a2, a3})
        assert len(pred["reference_asset_ids"]) >= 1
        # Locked sliders preserved verbatim
        assert pred["recipe"]["exposure_ev"] == pytest.approx(-0.65)
        assert pred["recipe"]["temp_shift"] == pytest.approx(-12.0)
        # Unlocked sliders follow personal taste
        assert pred["recipe"]["contrast"] > 8.0
        assert pred["recipe"]["highlights"] < -10.0
        assert pred["recipe"]["shadows"] > 6.0
        assert pred["explanation"]

    db.close()


# ---------------------------------------------------------------------------
# Gate 3: Pets Re-ID & Strict Person/Pet Isolation (0 MiB VRAM)
# ---------------------------------------------------------------------------


def test_s2c_e2e_gate3_pets_reid_isolation_and_cpu_only(tmp_path: Path) -> None:
    # Enforce 0 MiB VRAM invariant: ONNX Runtime must be CPU-only (no CUDA provider)
    providers = ort.get_available_providers()
    assert "CPUExecutionProvider" in providers
    assert "CUDAExecutionProvider" not in providers

    pet_vec = _unit_vec(21)

    class _CpuPetEngine:
        model_id = "test/cpu_pet_reid"

        def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]:
            return [
                DetectedPet(
                    bbox_x=0.20,
                    bbox_y=0.18,
                    bbox_w=0.52,
                    bbox_h=0.56,
                    det_score=0.96,
                    species="dog",
                    embedding_f32=pet_vec,
                )
            ]

    app, _cfg, db = _make_stack(tmp_path, pet_engine=_CpuPetEngine())
    lib_root = tmp_path / "family_and_pets"
    _create_exif_gps_jpeg(lib_root / "human_sam.jpg", size=(640, 480))
    _create_exif_gps_jpeg(lib_root / "dog_milo.jpg", size=(640, 480), accent=(180, 130, 70))

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]
        lib_id = client.post(
            "/api/libraries",
            headers={CSRF_HEADER: csrf},
            json={"name": "Family", "root_path": str(lib_root)},
        ).json()["id"]
        assert reconcile_library(db, lib_id, enqueue_downstream=False).files_added == 2

        with db.read_conn() as rconn:
            by_fn = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }
        human_asset_id = by_fn["human_sam.jpg"]
        pet_asset_id = by_fn["dog_milo.jpg"]

        # Seed a human person & face detection
        with db.write_tx() as wconn:
            sam = faces_q.create_person(wconn, "Sam", entity_type="person")
            h_fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=human_asset_id,
                bbox_x=0.25,
                bbox_y=0.20,
                bbox_w=0.30,
                bbox_h=0.35,
                landmarks_5pt=[[0.3, 0.3], [0.45, 0.3], [0.37, 0.38], [0.32, 0.45], [0.43, 0.45]],
                det_score=0.97,
                quality_score=0.90,
                embedding_f32=_unit_vec(4).tobytes(),
                entity_type="person",
            )
            faces_q.assign_face(wconn, h_fid, person_id=sam.id, entity_type="person")

        # Run POST /api/assets/{id}/pets/detect -> creates entity_type='pet'
        det_resp = client.post(
            f"/api/assets/{pet_asset_id}/pets/detect",
            headers={CSRF_HEADER: csrf},
        )
        assert det_resp.status_code == 200, det_resp.text
        det = det_resp.json()
        assert det["detected_count"] == 1
        assert len(det["faces"]) == 1
        pet_face = det["faces"][0]
        assert pet_face["entity_type"] == "pet"
        pet_face_id = pet_face["id"]

        # Name detected pet via /api/faces/{id}/assign
        assign_resp = client.post(
            f"/api/faces/{pet_face_id}/assign",
            headers={CSRF_HEADER: csrf},
            json={"new_person_name": "Milo", "entity_type": "pet"},
        )
        assert assign_resp.status_code == 200, assign_resp.text
        assert assign_resp.json()["face"]["entity_type"] == "pet"

        # Verify strict isolation via GET /api/people?entity_type=...
        pets_only = client.get("/api/people", params={"entity_type": "pet"}).json()
        assert [p["name"] for p in pets_only["people"]] == ["Milo"]
        assert all(p["entity_type"] == "pet" for p in pets_only["people"])
        assert all(c["entity_type"] == "pet" for c in pets_only["clusters"])

        humans_only = client.get("/api/people", params={"entity_type": "person"}).json()
        assert [p["name"] for p in humans_only["people"]] == ["Sam"]
        assert all(p["entity_type"] == "person" for p in humans_only["people"])

        all_entities = client.get("/api/people", params={"entity_type": "all"}).json()
        assert {p["name"] for p in all_entities["people"]} == {"Sam", "Milo"}

    db.close()


# ---------------------------------------------------------------------------
# Gate 4: Syncthing Inbox, Encrypted Static Gallery (chmod a-w), Tailscale Auth & CLI
# ---------------------------------------------------------------------------


def test_s2c_e2e_gate4_inbox_encrypted_gallery_tailscale_auth_and_cli(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    static_dir = tmp_path / "pwa_dist"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<!doctype html><html><body>Mirrormere Mobile PWA</body></html>",
        encoding="utf-8",
    )
    (static_dir / "manifest.webmanifest").write_text(
        json.dumps({"name": "Mirrormere", "display": "standalone"}),
        encoding="utf-8",
    )

    bearer_secret = "mirrormere-e2e-tailscale-token-9876543210abcdef"
    app, cfg, db = _make_stack(tmp_path, bearer_token=bearer_secret, static_dir=static_dir)

    # 4A. Syncthing Inbox: skip .syncthing.*.tmp & unsettled files; ingest settled photos
    inbox_dir = tmp_path / "phone_inbox"
    settled_photo = _create_exif_gps_jpeg(inbox_dir / "settled_beach.jpg", size=(800, 600))
    unsettled_photo = _create_exif_gps_jpeg(inbox_dir / "uploading_now.jpg", size=(800, 600))
    syncthing_tmp = _create_exif_gps_jpeg(inbox_dir / ".syncthing.IMG_0099.jpg.tmp", size=(640, 480))

    # Backdate settled_photo mtime by 120s so it clears settle_seconds=30; leave others fresh
    old_ts = time.time() - 120.0
    os.utime(settled_photo, (old_ts, old_ts))
    now_ts = time.time()
    os.utime(unsettled_photo, (now_ts, now_ts))
    os.utime(syncthing_tmp, (old_ts, old_ts))  # even if old, .syncthing.*.tmp must ALWAYS be skipped

    auth_headers = {"Authorization": f"Bearer {bearer_secret}"}

    with TestClient(app) as client:
        # 4B. Tailscale Bearer Auth enforcement
        assert client.get("/").status_code == 200
        assert client.get("/manifest.webmanifest").status_code == 200
        assert client.get("/api/bootstrap").status_code == 401
        assert client.get("/api/briefing").status_code == 401
        assert client.get("/api/briefing", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/media/asset/1/micro").status_code == 401

        boot_resp = client.get("/api/bootstrap", headers=auth_headers)
        assert boot_resp.status_code == 200
        csrf = boot_resp.json()["csrf_token"]
        mut_headers = {**auth_headers, CSRF_HEADER: csrf}

        assert client.get("/api/briefing", headers=auth_headers).status_code == 200

        # Register inbox library with is_inbox=True, settle_seconds=30
        lib_resp = client.post(
            "/api/libraries",
            headers=mut_headers,
            json={
                "name": "Phone Sync Inbox",
                "root_path": str(inbox_dir),
                "is_inbox": True,
                "settle_seconds": 30,
            },
        )
        assert lib_resp.status_code == 201, lib_resp.text
        lib_id = lib_resp.json()["id"]
        assert lib_resp.json()["is_inbox"] is True
        assert lib_resp.json()["settle_seconds"] == 30

        scan_summary = reconcile_library(db, lib_id, enqueue_downstream=False)
        assert scan_summary.files_added == 1
        with db.read_conn() as rconn:
            ingested = [
                (int(r["id"]), str(r["filename"]))
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            ]
        assert len(ingested) == 1
        asset_id, ingested_name = ingested[0]
        assert ingested_name == "settled_beach.jpg"

        # Add a distinctive private caption + create manual collection
        secret_caption = "SECRET_FAMILY_BEACH_CAPTION_S2C_E2E_88421"
        patch_asset = client.patch(
            f"/api/assets/{asset_id}",
            headers=mut_headers,
            json={"user_caption": secret_caption},
        )
        assert patch_asset.status_code == 200

        col_resp = client.post(
            "/api/collections",
            headers=mut_headers,
            json={"name": "Coastal Retreat", "kind": "manual"},
        )
        assert col_resp.status_code == 201
        col_id = col_resp.json()["id"]
        add_items = client.post(
            f"/api/collections/{col_id}/items",
            headers=mut_headers,
            json={"asset_ids": [asset_id]},
        )
        assert add_items.status_code == 200

        # 4C. Lock source library read-only (chmod -R a-w) & verify encrypted static gallery export
        checksum_before = _sha256_file(settled_photo)
        files_before = sorted(p.name for p in inbox_dir.iterdir())
        _chmod_tree_ro(inbox_dir)
        try:
            enc_dir = tmp_path / "encrypted_gallery_out"
            passphrase = "Correct-Horse-Battery-Mirrormere-2026!"
            export_resp = client.post(
                f"/api/collections/{col_id}/export-gallery",
                headers=mut_headers,
                json={
                    "title": "Coastal Retreat",
                    "subtitle": "Private family link",
                    "output_dir": str(enc_dir),
                    "password": passphrase,
                    "max_long_edge": 1200,
                    "include_captions": True,
                    "include_dates": True,
                },
            )
            assert export_resp.status_code == 200, export_resp.text
            exp = export_resp.json()
            assert exp["collection_id"] == col_id
            assert exp["asset_count"] == 1
            assert exp["encrypted"] is True
            assert exp["total_bytes"] > 0

            index_html = Path(exp["index_html_path"])
            assert index_html.is_file()
            # Per-photo binary .webp.enc + lightweight manifest.enc + index.html (zero plaintext WebP files!)
            exported_files = sorted(p.relative_to(enc_dir).as_posix() for p in enc_dir.rglob("*") if p.is_file())
            assert exported_files == [
                "images/0001.webp.enc",
                "index.html",
                "manifest.enc",
                "thumbs/0001.webp.enc",
            ]

            html_text = index_html.read_text(encoding="utf-8")
            html_bytes = index_html.read_bytes()
            manifest_raw = (enc_dir / "manifest.enc").read_text(encoding="utf-8")
            assert "crypto.subtle" in html_text
            assert "IntersectionObserver" in html_text
            assert "createObjectURL" in html_text
            assert "ENCRYPTED_GALLERY_CONFIG" in html_text
            assert "https://" not in html_text  # zero external CDN links
            for text_blob in (html_text, manifest_raw):
                assert secret_caption not in text_blob
                assert "Coastal Retreat" not in text_blob  # title is encrypted inside payload too
                assert "settled_beach.jpg" not in text_blob
                assert "UklGR" not in text_blob  # base64("RIFF") must not leak in plaintext
            assert b"WEBP" not in html_bytes

            # Parse encrypted manifest.enc envelope & verify AES-256-GCM decryption + per-photo binary .webp.enc
            envelope = json.loads(manifest_raw)
            assert envelope["v"] == 2
            assert envelope["cipher"] == "AES-256-GCM"
            assert envelope["kdf"] == "PBKDF2-SHA256"

            with pytest.raises(InvalidTag):
                decrypt_gallery_envelope(envelope, "wrong-passphrase")

            decrypted = decrypt_gallery_envelope(envelope, passphrase)
            assert decrypted["title"] == "Coastal Retreat"
            assert decrypted["items"][0]["caption"] == secret_caption
            salt = base64.b64decode(envelope["salt_b64"])
            aes_key = derive_gallery_key(passphrase, salt, envelope["iterations"])
            dec_img = decrypt_gallery_binary((enc_dir / decrypted["items"][0]["image_enc"]).read_bytes(), aes_key)
            dec_thumb = decrypt_gallery_binary((enc_dir / decrypted["items"][0]["thumb_enc"]).read_bytes(), aes_key)
            assert dec_img[:4] == b"RIFF" and dec_img[8:12] == b"WEBP"
            assert dec_thumb[:4] == b"RIFF" and dec_thumb[8:12] == b"WEBP"

            # Verify zero mutations on chmod -R a-w source library
            assert _sha256_file(settled_photo) == checksum_before
            assert sorted(p.name for p in inbox_dir.iterdir()) == files_before

            # 4D. CLI verification: `mirrormere token --json` and `mirrormere export-gallery --json`
            monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(cfg.data_dir))
            monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cfg.cache_dir))
            monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(cfg.config_dir))
            runner = CliRunner()

            tok_res = runner.invoke(cli.app, ["token", "--json"])
            assert tok_res.exit_code == 0, tok_res.output
            tok_data = json.loads(tok_res.output)
            assert len(tok_data["token"]) >= 32
            assert tok_data["header"] == f"Authorization: Bearer {tok_data['token']}"

            cli_out_dir = tmp_path / "cli_gallery_out"
            gal_res = runner.invoke(
                cli.app,
                [
                    "export-gallery",
                    str(col_id),
                    "--output",
                    str(cli_out_dir),
                    "--password",
                    passphrase,
                    "--max-edge",
                    "1024",
                    "--json",
                ],
            )
            assert gal_res.exit_code == 0, gal_res.output
            gal_data = json.loads(gal_res.output)
            assert gal_data["collection_id"] == col_id
            assert gal_data["asset_count"] == 1
            assert gal_data["encrypted"] is True
            assert Path(gal_data["index_html_path"]).is_file()
            assert secret_caption not in Path(gal_data["index_html_path"]).read_text(encoding="utf-8")
        finally:
            _chmod_tree_rw(inbox_dir)

    db.close()
