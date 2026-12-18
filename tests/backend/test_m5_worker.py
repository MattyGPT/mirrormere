"""Comprehensive synthetic tests for Milestone 5 Wave 2 worker features:
1. Print-ready Photo Book PDF (ReportLab) & 300-DPI spread JPEG ZIP export + O_RDONLY immutability + palette extraction.
2. Pseudonymized Gemini `cloud_book_curate` (zero real person names leaked, deterministic Person_A/Person_B unmapping, hallucinated asset_id drop).
3. Battery/AC power governance (auto-pause heavy lanes on battery, preserve manual user pauses on AC resume) + idle DB maintenance.

Zero access to ~/photos: all tests use temporary synthetic fixtures in pytest tmp_path.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    BookExportRequest,
    CloudApproveRequest,
    LibraryCreate,
    ParametricRecipe,
    PhotoBookCreateRequest,
    SlotAssignRequest,
    SpreadCreateRequest,
    SystemHealthOut,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.book_exporter import (
    export_photo_book,
    extract_spread_palette,
)
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import WorkerSupervisor

# ---------------------------------------------------------------------------
# Synthetic helpers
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
    assert 5 in res.applied_versions
    set_secret(
        GEMINI_API_KEY_NAME,
        "AIzaSyTESTKEY000000000000000000000005678",
        data_dir=cfg.data_dir,
        use_keyring=False,
    )
    return db, cfg


def _create_jpeg(
    path: Path,
    *,
    size: tuple[int, int],
    color: tuple[int, int, int],
    with_gps: bool = True,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([w // 12, h // 12, w - w // 12, h - h // 12], outline=(245, 220, 140), width=max(2, w // 120))
    draw.ellipse([w // 4, h // 4, (3 * w) // 4, (3 * h) // 4], fill=(210, 95, 75))

    if with_gps:
        exif = Image.Exif()
        exif[0x010F] = "Fujifilm"
        exif[0x0110] = "X-T5"
        exif_ifd = exif.get_ifd(0x8769)
        exif_ifd[0x9003] = "2025:07:20 17:45:00"
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = "N"
        gps_ifd[2] = (IFDRational(36, 1), IFDRational(33, 1), IFDRational(2000, 100))
        gps_ifd[3] = "W"
        gps_ifd[4] = (IFDRational(121, 1), IFDRational(55, 1), IFDRational(1500, 100))
        img.save(path, format="JPEG", quality=90, exif=exif.tobytes())
    else:
        img.save(path, format="JPEG", quality=90)
    return path


def _chmod_tree(root: Path, *, writable: bool) -> None:
    if not root.exists():
        return
    if writable:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            dp.chmod(dp.stat().st_mode | stat.S_IWUSR)
            for name in dirnames:
                p = dp / name
                p.chmod(p.stat().st_mode | stat.S_IWUSR)
            for name in filenames:
                p = dp / name
                p.chmod(p.stat().st_mode | stat.S_IWUSR)
    else:
        for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
            dp = Path(dirpath)
            for name in filenames:
                p = dp / name
                p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            dp.chmod(dp.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        rel = p.relative_to(root).as_posix()
        snap[rel] = (st.st_size, st.st_mtime_ns)
    return snap


def _ingest_library(db: Database, cfg: BootstrapConfig, root: Path) -> list[int]:
    with db.write_tx() as wconn:
        lib = libs_q.create_library(wconn, LibraryCreate(name="M5 Test Lib", root_path=str(root)))
    reconcile_library(db, lib.id)
    run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)
    with db.read_conn() as rconn:
        rows = rconn.execute(
            "SELECT id FROM assets WHERE library_id = ? ORDER BY rel_path ASC",
            (lib.id,),
        ).fetchall()
    return [int(r["id"]) for r in rows]


class _MockBookCurateTransport:
    """Captures outgoing prompts & images and returns a scripted book curation payload."""

    def __init__(self, response_data: dict[str, Any]) -> None:
        self.response_data = response_data
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.calls.append(
            {
                "model_id": model_id,
                "prompt": prompt,
                "image_count": len(images),
                "images": images,
                "schema": response_schema,
            }
        )
        return CloudJsonResponse(
            data=self.response_data,
            input_tokens=620,
            output_tokens=290,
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
        raise NotImplementedError

    def list_models(self) -> list[dict[str, Any]]:
        return []

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


# ---------------------------------------------------------------------------
# Test 1: Print-Ready Photo Book PDF + 300-DPI Spread JPEGs + Immutability
# ---------------------------------------------------------------------------


def test_photo_book_pdf_and_spread_jpegs_export_immutable(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "photos_ro"
    _create_jpeg(lib_root / "01_highres.jpg", size=(3600, 2700), color=(40, 95, 160))
    _create_jpeg(lib_root / "02_variant_base.jpg", size=(3200, 2400), color=(120, 75, 50))
    _create_jpeg(lib_root / "03_lowres.jpg", size=(600, 450), color=(55, 145, 95))

    asset_ids = _ingest_library(db, cfg, lib_root)
    assert len(asset_ids) == 3
    high_id, var_asset_id, low_id = asset_ids

    # Attach active ParametricRecipe to high_id
    with db.write_tx() as wconn:
        ec_q.save_edit_stack(
            wconn,
            high_id,
            ParametricRecipe(
                crop_x=0.05,
                crop_y=0.05,
                crop_w=0.90,
                crop_h=0.90,
                exposure_ev=0.35,
                contrast=12.0,
                saturation=8.0,
            ),
            source="user",
        )

        # Create an approved Nano Banana 3 lossless PNG variant on var_asset_id
        var_approval = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_cleanup_nano",
                asset_ids=[var_asset_id],
                instruction="Clean background power lines",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )
        var_rel = "aa/test_variant_print.png"
        var_path = cfg.variants_dir / var_rel
        var_path.parent.mkdir(parents=True, exist_ok=True)
        var_img = Image.new("RGB", (2400, 1800), color=(25, 130, 175))
        var_buf = io.BytesIO()
        var_img.save(var_buf, format="PNG")
        var_bytes = var_buf.getvalue()
        var_path.write_bytes(var_bytes)
        variant = ec_q.create_asset_variant(
            wconn,
            asset_id=var_asset_id,
            variant_type="generative_cleanup",
            approval_id=var_approval.approval_id,
            rel_path=var_rel,
            width=2400,
            height=1800,
            byte_size=len(var_bytes),
            sha256=hashlib.sha256(var_bytes).hexdigest(),
            fmt="png",
            model_id="gemini-nano-banana-3",
            prompt_text="Clean background power lines",
            status="accepted",
            is_active=True,
        )

        # Seed VLM dominant colors on high_id (to test VLM palette path vs quantization fallback)
        vlm_cfg_id = faces_q.ensure_face_model_config(wconn)
        wconn.execute(
            """
            INSERT INTO vlm_annotations (
                asset_id, model_config_id, is_active,
                scene_summary, dominant_colors_json, aesthetic_tier, raw_response_json
            )
            VALUES (?, ?, 1, 'Coastal cliffs at dusk', ?, 5, '{}')
            """,
            (high_id, vlm_cfg_id, json.dumps(["#285FA0", "#E6C878"])),
        )

        # Create 4-spread photo book (280x216 mm + 3 mm bleed)
        book = books_q.create_photo_book(
            wconn,
            PhotoBookCreateRequest(
                title="Pacific Coast Autumn",
                subtitle="October 2025",
                page_width_mm=280.0,
                page_height_mm=216.0,
                bleed_mm=3.0,
                min_print_dpi=240,
                narrative_arc_summary="Foggy mornings giving way to golden cliffs.",
            ),
        )
        cover_spread_id = book.spreads[0].id
        books_q.upsert_slot(
            wconn,
            book.id,
            cover_spread_id,
            SlotAssignRequest(slot_index=0, asset_id=high_id),
        )
        book = books_q.add_spread(
            wconn,
            book.id,
            SpreadCreateRequest(template="title", chapter_title="Pacific Coast Autumn"),
        )
        assert book is not None
        book = books_q.add_spread(
            wconn,
            book.id,
            SpreadCreateRequest(template="1up_full_bleed", caption="Low-res archival snapshot"),
        )
        assert book is not None
        low_spread_id = book.spreads[-1].id
        books_q.upsert_slot(
            wconn,
            book.id,
            low_spread_id,
            SlotAssignRequest(slot_index=0, asset_id=low_id, caption="Low resolution check"),
        )
        book = books_q.add_spread(
            wconn,
            book.id,
            SpreadCreateRequest(template="2up_asymmetric", chapter_title="Golden Hour"),
        )
        assert book is not None
        two_up_id = book.spreads[-1].id
        books_q.upsert_slot(
            wconn,
            book.id,
            two_up_id,
            SlotAssignRequest(
                slot_index=0,
                asset_id=var_asset_id,
                variant_id=variant.id,
                caption="Cleaned variant",
            ),
        )
        books_q.upsert_slot(
            wconn,
            book.id,
            two_up_id,
            SlotAssignRequest(
                slot_index=1,
                asset_id=high_id,
                crop_json={"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8},
                caption="Cropped detail",
            ),
        )

    # Verify palette extractor uses VLM colors + Pillow quantization fallback
    palette = extract_spread_palette(db, cfg, [high_id, low_id], max_colors=5)
    assert "#285FA0" in palette
    assert "#E6C878" in palette
    assert len(palette) >= 3
    assert all(re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in palette)

    # Lock source library directory strictly read-only (chmod -R a-w)
    before_snap = _snapshot_tree(lib_root)
    _chmod_tree(lib_root, writable=False)
    try:
        # 1) Print-ready PDF export
        pdf_res = export_photo_book(db, cfg, book.id, BookExportRequest(format="pdf"))
        pdf_path = Path(pdf_res.output_path)
        assert pdf_path.is_file()
        assert pdf_res.format == "pdf"
        assert pdf_res.page_count == 4
        assert pdf_res.byte_size == pdf_path.stat().st_size
        assert pdf_res.byte_size > 2000
        assert pdf_res.dpi_warning_count >= 1

        pdf_bytes = pdf_path.read_bytes()
        assert pdf_bytes.startswith(b"%PDF-")

        # Verify exact page count & MediaBox dimensions including bleed:
        # (280 + 2*3) mm x (216 + 2*3) mm = 286mm x 222mm = 810.71pt x 629.29pt
        page_markers = re.findall(rb"/Type\s*/Page\b(?!s)", pdf_bytes)
        assert len(page_markers) == 4
        mediabox = re.search(
            rb"/MediaBox\s*\[\s*0(?:\.0+)?\s+0(?:\.0+)?\s+([0-9.]+)\s+([0-9.]+)\s*\]",
            pdf_bytes,
        )
        assert mediabox is not None
        box_w_pt = float(mediabox.group(1))
        box_h_pt = float(mediabox.group(2))
        expected_w_pt = (280.0 + 6.0) * 72.0 / 25.4
        expected_h_pt = (216.0 + 6.0) * 72.0 / 25.4
        assert abs(box_w_pt - expected_w_pt) < 1.0
        assert abs(box_h_pt - expected_h_pt) < 1.0

        # 2) 300-DPI Spread JPEGs ZIP export
        zip_res = export_photo_book(db, cfg, book.id, BookExportRequest(format="spread_jpegs"))
        zip_path = Path(zip_res.output_path)
        assert zip_path.is_file()
        assert zip_res.format == "spread_jpegs"
        assert zip_res.page_count == 4
        assert zip_res.download_filename.endswith("_spreads.zip")

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = sorted(zf.namelist())
            assert names == ["spread_001.jpg", "spread_002.jpg", "spread_003.jpg", "spread_004.jpg"]
            with Image.open(io.BytesIO(zf.read("spread_001.jpg"))) as im1:
                assert im1.format == "JPEG"
                expected_px_w = int(round(286.0 * 300.0 / 25.4))
                expected_px_h = int(round(222.0 * 300.0 / 25.4))
                assert im1.size == (expected_px_w, expected_px_h)
                dpi = im1.info.get("dpi")
                assert dpi is not None
                assert round(dpi[0]) == 300 and round(dpi[1]) == 300

        # Verify ZERO modifications inside read-only source library
        after_snap = _snapshot_tree(lib_root)
        assert after_snap == before_snap

        with db.read_conn() as rconn:
            row = rconn.execute("SELECT status FROM photo_books WHERE id = ?", (book.id,)).fetchone()
            assert row is not None and row["status"] == "exported"
    finally:
        _chmod_tree(lib_root, writable=True)


# ---------------------------------------------------------------------------
# Test 2: Pseudonymized cloud_book_curate
# ---------------------------------------------------------------------------


def test_cloud_book_curate_pseudonymizes_and_unmaps_people(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "curate_lib"
    _create_jpeg(lib_root / "a_beach.jpg", size=(1600, 1200), color=(45, 130, 195))
    _create_jpeg(lib_root / "b_trail.jpg", size=(1600, 1200), color=(65, 135, 70))
    _create_jpeg(lib_root / "c_sunset.jpg", size=(1600, 1200), color=(215, 110, 65))

    asset_ids = _ingest_library(db, cfg, lib_root)
    assert len(asset_ids) == 3
    a1, a2, a3 = asset_ids

    with db.write_tx() as wconn:
        # Create two named people: "Evie" (-> Person_A) and "Matt" (-> Person_B)
        evie = faces_q.create_person(wconn, "Evie")
        matt = faces_q.create_person(wconn, "Matt")
        model_cfg_id = faces_q.ensure_face_model_config(wconn)
        emb1 = np.ones(512, dtype=np.float32).tobytes()
        emb2 = (np.ones(512, dtype=np.float32) * 0.5).tobytes()
        wconn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, person_id,
                bbox_x, bbox_y, bbox_w, bbox_h, landmarks_5pt_json,
                det_score, quality_score, embedding_f32, assignment_state
            )
            VALUES (?, ?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.99, 0.95, ?, 'user_confirmed')
            """,
            (a1, model_cfg_id, evie.id, emb1),
        )
        wconn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, person_id,
                bbox_x, bbox_y, bbox_w, bbox_h, landmarks_5pt_json,
                det_score, quality_score, embedding_f32, assignment_state
            )
            VALUES (?, ?, ?, 0.5, 0.2, 0.2, 0.2, '[]', 0.98, 0.92, ?, 'user_confirmed')
            """,
            (a2, model_cfg_id, matt.id, emb2),
        )
        # Put real names in user_caption & VLM summary too — pseudonymizer must scrub ALL of them!
        wconn.execute(
            "UPDATE assets SET user_caption = 'Evie laughing on the pier' WHERE id = ?",
            (a1,),
        )
        wconn.execute(
            """
            INSERT INTO vlm_annotations (
                asset_id, model_config_id, is_active, scene_summary, aesthetic_tier, raw_response_json
            )
            VALUES (?, ?, 1, 'Matt hiking coastal trail at golden hour', 5, '{}')
            """,
            (a2, model_cfg_id),
        )

        # Create book with these 3 photos
        book = books_q.create_photo_book(
            wconn,
            PhotoBookCreateRequest(
                title="Summer with Evie and Matt",
                subtitle="California Coast",
            ),
        )
        cover_id = book.spreads[0].id
        books_q.upsert_slot(wconn, book.id, cover_id, SlotAssignRequest(slot_index=0, asset_id=a1))
        book = books_q.add_spread(wconn, book.id, SpreadCreateRequest(template="2up_asymmetric"))
        assert book is not None
        sp2_id = book.spreads[1].id
        books_q.upsert_slot(wconn, book.id, sp2_id, SlotAssignRequest(slot_index=0, asset_id=a2))
        books_q.upsert_slot(wconn, book.id, sp2_id, SlotAssignRequest(slot_index=1, asset_id=a3))

        approval = ec_q.create_cloud_approval_and_job(
            wconn,
            CloudApproveRequest(
                operation_type="cloud_book_curate",
                book_id=book.id,
                pseudonymize_people=True,
                instruction="Tell the story of Evie and Matt along the coast.",
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

    mock_transport = _MockBookCurateTransport(
        {
            "narrative_arc_summary": "A sunlit coastal journey featuring Person_A and Person_B from pier to sunset.",
            "spreads": [
                {
                    "template": "cover",
                    "chapter_title": "Person_A by the Sea",
                    "caption": "Opening frame of Person_A",
                    "slots": [
                        {"slot_index": 0, "asset_id": a1, "caption": "Person_A on the pier"},
                    ],
                },
                {
                    "template": "2up_asymmetric",
                    "chapter_title": "Trail & Dusk with Person_B",
                    "caption": "Person_B leads into twilight",
                    "slots": [
                        {"slot_index": 0, "asset_id": a2, "caption": "Person_B hiking"},
                        # Hallucinated/unapproved asset_id MUST be dropped!
                        {"slot_index": 1, "asset_id": 999999, "caption": "Invalid photo"},
                        {"slot_index": 2, "asset_id": a3, "caption": "Golden horizon"},
                    ],
                },
            ],
        }
    )

    processed = run_worker_once(
        db,
        cfg,
        lanes=("cloud_optin",),
        cloud_transport=mock_transport,
    )
    assert processed == 1
    assert len(mock_transport.calls) == 1

    sent_prompt: str = mock_transport.calls[0]["prompt"]
    # Zero real person names leaked anywhere in outgoing prompt!
    assert "evie" not in sent_prompt.lower()
    assert "matt" not in sent_prompt.lower()
    assert "Person_A" in sent_prompt
    assert "Person_B" in sent_prompt

    # Uploaded proxies must also be strictly EXIF/GPS-stripped
    for img_bytes, mime in mock_transport.calls[0]["images"]:
        assert mime == "image/jpeg"
        with Image.open(io.BytesIO(img_bytes)) as im:
            assert len(im.getexif()) == 0

    # Verify DB persisted unmapped real names & dropped hallucinated asset_id=999999
    with db.read_conn() as rconn:
        updated = books_q.get_photo_book_detail(rconn, book.id)
        assert updated is not None
        assert updated.narrative_arc_summary is not None
        assert "Evie" in updated.narrative_arc_summary
        assert "Matt" in updated.narrative_arc_summary
        assert "Person_A" not in updated.narrative_arc_summary
        assert "Person_B" not in updated.narrative_arc_summary

        assert len(updated.spreads) == 2
        sp0, sp1 = updated.spreads
        assert sp0.chapter_title == "Evie by the Sea"
        assert sp0.caption == "Opening frame of Evie"
        assert sp0.slots[0].caption == "Evie on the pier"
        assert sp0.slots[0].asset_id == a1

        assert sp1.chapter_title == "Trail & Dusk with Matt"
        assert sp1.caption == "Matt leads into twilight"
        placed_ids = [s.asset_id for s in sp1.slots if s.asset_id is not None]
        assert placed_ids == [a2, a3]
        assert 999999 not in placed_ids
        assert sp1.slots[0].caption == "Matt hiking"

        ledger = rconn.execute(
            "SELECT status, operation_type FROM ai_usage_ledger WHERE approval_id = ?",
            (approval.approval_id,),
        ).fetchone()
        assert ledger is not None
        assert ledger["status"] == "succeeded"
        assert ledger["operation_type"] == "cloud_book_curate"

        ap_row = rconn.execute(
            "SELECT status FROM ai_approvals WHERE id = ?",
            (approval.approval_id,),
        ).fetchone()
        assert ap_row is not None and ap_row["status"] == "consumed"


# ---------------------------------------------------------------------------
# Test 3: Battery/AC Power Governance + Manual Pause Preservation + Idle Maintenance
# ---------------------------------------------------------------------------


def test_supervisor_battery_governance_and_idle_maintenance(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)

    # Manually pause `vlm_local`; keep `face_cpu` running
    with db.write_tx() as wconn:
        jobs_q.pause_lane(wconn, "vlm_local")
        settings_q.patch_settings(wconn, {"pause_on_battery": "true"})

    power_state = {"on_ac": False, "pct": 48}

    def _mock_health() -> SystemHealthOut:
        return SystemHealthOut(
            on_ac_power=bool(power_state["on_ac"]),
            battery_pct=int(power_state["pct"]),
            disk_free_gib=120.0,
            ram_used_pct=42.0,
            warnings=[] if power_state["on_ac"] else ["Running on battery power"],
        )

    sup = WorkerSupervisor(
        db,
        cfg,
        enable_watchers=False,
        apply_nice=False,
        health_provider=_mock_health,
    )

    # 1) On battery -> auto-pauses running `face_cpu`, leaves manually-paused `vlm_local` untouched
    h1 = sup.check_system_health_once()
    assert h1.on_ac_power is False
    assert sup.is_lane_battery_paused("face_cpu") is True
    assert sup.is_lane_battery_paused("vlm_local") is False

    with db.read_conn() as rconn:
        states = {
            str(r["lane"]): str(r["state"])
            for r in rconn.execute("SELECT lane, state FROM pipeline_lanes").fetchall()
        }
    assert states["face_cpu"] == "paused_user"
    assert states["vlm_local"] == "paused_user"
    assert states["ingest_fast"] == "running"

    # 2) AC restored -> auto-resumes `face_cpu`, MUST preserve manual pause on `vlm_local`!
    power_state["on_ac"] = True
    power_state["pct"] = 100
    h2 = sup.check_system_health_once()
    assert h2.on_ac_power is True
    assert sup.is_lane_battery_paused("face_cpu") is False
    assert sup.is_lane_battery_paused("vlm_local") is False

    with db.read_conn() as rconn:
        states2 = {
            str(r["lane"]): str(r["state"])
            for r in rconn.execute("SELECT lane, state FROM pipeline_lanes").fetchall()
        }
    assert states2["face_cpu"] == "running"
    assert states2["vlm_local"] == "paused_user"

    # 3) If user disables `pause_on_battery`, going on battery does NOT pause `face_cpu`
    with db.write_tx() as wconn:
        settings_q.patch_settings(wconn, {"pause_on_battery": "false"})
    power_state["on_ac"] = False
    sup.check_system_health_once()
    assert sup.is_lane_battery_paused("face_cpu") is False
    with db.read_conn() as rconn:
        fc_state = rconn.execute(
            "SELECT state FROM pipeline_lanes WHERE lane = 'face_cpu'"
        ).fetchone()["state"]
    assert fc_state == "running"

    # 4) Idle maintenance skips when active lease exists, runs cleanly when idle
    sup._register_lease(123, "worker-test", 60_000)
    assert sup.run_idle_maintenance_if_idle() is None
    sup._unregister_lease(123)

    maint = sup.run_idle_maintenance_if_idle()
    assert maint is not None
    assert maint.get("optimized") is True
