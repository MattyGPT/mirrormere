"""End-to-end Milestone 5 & v1.0 release acceptance verification suite.

Proves every Milestone 5 acceptance gate with isolated synthetic fixtures:
1. Photo book DPI & print-ready PDF export gate:
   - 800x600 low-res photo in 280x216mm 1up_full_bleed -> effective_dpi < 240 & dpi_warning=True
   - High-res photo + accepted Nano Banana 3 variant + active parametric edit
   - POST /api/books/{id}/export & GET /api/books/{id}/exports/{filename}
   - Valid multi-page %PDF- with exact mm MediaBox dimensions (page + 2*bleed)
   - Zero writes / mtime / SHA-256 changes on chmod -R a-w source library
2. Pseudonymized Gemini book curation gate:
   - POST /api/cloud/estimate + POST /api/cloud/approve (cloud_book_curate, pseudonymize_people=True, sync_execute=True)
   - Mocked CloudTransport confirms real person names NEVER leave the machine (Person_A/Person_B sent instead)
   - Returned narrative arc, chapters, and captions unmap cleanly back to real names
   - Append-only ai_usage_ledger records the call
3. Online backup & restore drill:
   - POST /api/ops/backup (VACUUM INTO + zstd) with active WAL writes in flight
   - restore_backup_to_path into a fresh temp DB
   - PRAGMA integrity_check == 'ok' AND hybrid_search() query returns expected hits with zero corruption
4. Ops health, dead-letter, non-secret settings export/import & headless CLI checks:
   - POST /api/ops/verify, GET /api/pipeline/status (system_health), GET /api/pipeline/dead-letter + retry
   - GET /api/settings/export NEVER contains stored Gemini API key; POST /api/settings/import ignores secrets
   - CLI: mirrormere backup --json, mirrormere verify --json, mirrormere export-book --json
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import AssetUpdateRequest, LibraryCreate, ParametricRecipe
from mirrormere.ops.backup import restore_backup_to_path
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.queue import run_worker_once


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_jpeg(path: Path, *, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([w // 10, h // 10, w - w // 10, h - h // 10], outline=(240, 210, 120), width=max(3, w // 120))
    draw.ellipse([w // 4, h // 4, (3 * w) // 4, (3 * h) // 4], fill=(195, 110, 80))
    img.save(path, format="JPEG", quality=92)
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


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    snap: dict[str, tuple[int, int, str]] = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        rel = p.relative_to(root).as_posix()
        digest = _sha256_file(p) if p.is_file() else "DIR"
        snap[rel] = (st.st_size, st.st_mtime_ns, digest)
    return snap


def _make_stack(
    tmp_path: Path,
    *,
    cloud_transport: Any | None = None,
) -> tuple[BootstrapConfig, Database, Any]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 5 in res.applied_versions
    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        cloud_transport=cloud_transport,
    )
    return cfg, db, app


def _ingest_dir(db: Database, cfg: BootstrapConfig, photos_dir: Path, name: str = "M5 Lib") -> list[int]:
    with db.write_tx() as conn:
        lib = libs_q.create_library(conn, LibraryCreate(name=name, root_path=str(photos_dir)))
    reconcile_library(db, lib.id)
    run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), max_jobs=100)
    with db.read_conn() as conn:
        rows = conn.execute(
            "SELECT id FROM assets WHERE library_id = ? ORDER BY rel_path ASC",
            (lib.id,),
        ).fetchall()
    return [int(r["id"]) for r in rows]


def _seed_accepted_nano_variant(
    db: Database,
    cfg: BootstrapConfig,
    asset_id: int,
    *,
    size: tuple[int, int] = (3200, 2400),
) -> int:
    rel_path = f"asset_{asset_id}/nano_cleaned.png"
    full_path = cfg.variants_dir / rel_path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(55, 145, 125))
    ImageDraw.Draw(img).rectangle([80, 80, size[0] - 80, size[1] - 80], outline=(255, 245, 200), width=10)
    img.save(full_path, format="PNG")
    digest = _sha256_file(full_path)
    byte_size = full_path.stat().st_size

    with db.write_tx() as conn:
        approval_row = conn.execute(
            """
            INSERT INTO ai_approvals (
                scope_type, operation_type, provider, model_id,
                proxy_tier, max_proxy_long_edge, asset_count, asset_ids_json,
                estimated_input_tokens, estimated_output_tokens,
                estimated_cost_usd, max_budget_usd, status, expires_at
            )
            VALUES (
                'asset', 'cloud_cleanup_nano', 'gemini', 'gemini-nano-banana-3',
                'loupe_2560', 2560, 1, ?,
                1200, 1290, 0.05, 0.10, 'consumed',
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '+30 minutes')
            )
            RETURNING id
            """,
            (json.dumps([asset_id]),),
        ).fetchone()
        approval_id = int(approval_row["id"])
        variant = ec_q.create_asset_variant(
            conn,
            asset_id=asset_id,
            variant_type="generative_cleanup",
            approval_id=approval_id,
            model_id="gemini-nano-banana-3",
            prompt_text="Remove background power lines",
            rel_path=rel_path,
            fmt="png",
            width=size[0],
            height=size[1],
            byte_size=byte_size,
            sha256=digest,
            status="accepted",
            is_active=True,
        )
    return variant.id


class _CapturingBookCurateTransport:
    """Mock CloudTransport capturing outgoing prompt + images for pseudonymization audit."""

    def __init__(self, book_asset_ids: list[int]) -> None:
        self.book_asset_ids = list(book_asset_ids)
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
                "schema_keys": sorted(response_schema.keys()),
            }
        )
        a0 = self.book_asset_ids[0]
        a1 = self.book_asset_ids[-1]
        return CloudJsonResponse(
            data={
                "narrative_arc_summary": (
                    "A golden summer weekend shared by Person_A and Person_B along the coast."
                ),
                "spreads": [
                    {
                        "template": "cover",
                        "chapter_title": "Summer With Person_A",
                        "caption": "Opening cover starring Person_A at sunset",
                        "slots": [
                            {
                                "slot_index": 0,
                                "asset_id": a0,
                                "caption": "Person_A smiling by the shoreline",
                            }
                        ],
                    },
                    {
                        "template": "2up_asymmetric",
                        "chapter_title": "Person_A and Person_B on the Trail",
                        "caption": "Late afternoon portraits of Person_A and Person_B",
                        "slots": [
                            {
                                "slot_index": 0,
                                "asset_id": a0,
                                "caption": "Person_A overlooking the bay",
                            },
                            {
                                "slot_index": 1,
                                "asset_id": a1,
                                "caption": "Person_B adjusting the tripod",
                            },
                        ],
                    },
                ],
            },
            input_tokens=620,
            output_tokens=280,
            http_status=200,
        )

    def generate_image(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
    ) -> CloudImageResponse:
        raise NotImplementedError


# ============================================================================
# Gate 1: Photo Book DPI Warning & Print-Ready PDF Export on chmod -R a-w
# ============================================================================


def test_m5_e2e_photo_book_dpi_warning_variant_pdf_export_immutable(tmp_path: Path) -> None:
    cfg, db, app = _make_stack(tmp_path)
    photos_dir = tmp_path / "readonly_photos"
    _create_jpeg(photos_dir / "01_lowres_800x600.jpg", size=(800, 600), color=(140, 60, 50))
    _create_jpeg(photos_dir / "02_hires_4000x3000.jpg", size=(4000, 3000), color=(45, 95, 165))

    asset_ids = _ingest_dir(db, cfg, photos_dir, name="Immutable Book Lib")
    assert len(asset_ids) == 2
    lowres_id, hires_id = asset_ids

    variant_id = _seed_accepted_nano_variant(db, cfg, hires_id, size=(3600, 2700))

    # Lock source library strictly read-only (chmod -R a-w) before book editing & export
    _chmod_tree(photos_dir, writable=False)
    before_snap = _snapshot_tree(photos_dir)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Apply an active parametric edit recipe on the low-res photo too
            edit_resp = client.put(
                f"/api/assets/{lowres_id}/edits",
                headers=headers,
                json={"recipe": ParametricRecipe(exposure_ev=0.35, contrast=12.0).model_dump()},
            )
            assert edit_resp.status_code == 200

            # Create a 280x216mm landscape book (3mm bleed, 240 DPI minimum)
            create_resp = client.post(
                "/api/books",
                headers=headers,
                json={
                    "title": "Coastline Monograph",
                    "subtitle": "Limited Print Edition",
                    "page_width_mm": 280.0,
                    "page_height_mm": 216.0,
                    "bleed_mm": 3.0,
                    "min_print_dpi": 240,
                },
            )
            assert create_resp.status_code == 201
            book = create_resp.json()
            book_id = book["id"]

            # Add a 1up_full_bleed spread and place the 800x600 low-res photo
            s1_resp = client.post(
                f"/api/books/{book_id}/spreads",
                headers=headers,
                json={"template": "1up_full_bleed", "chapter_title": "Low-Res Test Spread"},
            )
            assert s1_resp.status_code == 200
            spread1 = s1_resp.json()["spreads"][-1]

            assign_low = client.put(
                f"/api/books/{book_id}/spreads/{spread1['id']}/slots",
                headers=headers,
                json={
                    "slot_index": 0,
                    "asset_id": lowres_id,
                    "caption": "800x600 low-res full bleed",
                },
            )
            assert assign_low.status_code == 200
            detail_low = assign_low.json()
            s1_updated = next(s for s in detail_low["spreads"] if s["id"] == spread1["id"])
            slot0 = s1_updated["slots"][0]
            assert slot0["effective_dpi"] is not None
            assert slot0["effective_dpi"] < 240.0
            assert slot0["dpi_warning"] is True
            assert s1_updated["has_dpi_warning"] is True
            assert detail_low["dpi_warning_count"] >= 1

            # Add a 2up_asymmetric spread with high-res original + accepted Nano Banana 3 variant
            s2_resp = client.post(
                f"/api/books/{book_id}/spreads",
                headers=headers,
                json={"template": "2up_asymmetric", "chapter_title": "Print Quality Spread"},
            )
            assert s2_resp.status_code == 200
            spread2 = s2_resp.json()["spreads"][-1]

            assign_hi_0 = client.put(
                f"/api/books/{book_id}/spreads/{spread2['id']}/slots",
                headers=headers,
                json={"slot_index": 0, "asset_id": hires_id, "caption": "High-res original"},
            )
            assert assign_hi_0.status_code == 200

            assign_hi_1 = client.put(
                f"/api/books/{book_id}/spreads/{spread2['id']}/slots",
                headers=headers,
                json={
                    "slot_index": 1,
                    "asset_id": hires_id,
                    "variant_id": variant_id,
                    "caption": "Accepted Nano Banana 3 variant",
                },
            )
            assert assign_hi_1.status_code == 200
            detail_hi = assign_hi_1.json()
            s2_updated = next(s for s in detail_hi["spreads"] if s["id"] == spread2["id"])
            assert all(sl["dpi_warning"] is False for sl in s2_updated["slots"])
            assert any(sl["variant_id"] == variant_id for sl in s2_updated["slots"])

            # Export print-ready PDF via API
            export_resp = client.post(
                f"/api/books/{book_id}/export",
                headers=headers,
                json={"format": "pdf"},
            )
            assert export_resp.status_code == 200
            export_data = export_resp.json()
            assert export_data["book_id"] == book_id
            assert export_data["format"] == "pdf"
            assert export_data["page_count"] == len(detail_hi["spreads"])
            assert export_data["page_count"] >= 2
            assert export_data["byte_size"] > 1000
            assert export_data["dpi_warning_count"] == 1
            download_filename = export_data["download_filename"]
            assert download_filename.endswith(".pdf")

            # Download exported PDF via API
            dl_resp = client.get(f"/api/books/{book_id}/exports/{download_filename}")
            assert dl_resp.status_code == 200
            assert "application/pdf" in dl_resp.headers["content-type"]
            pdf_bytes = dl_resp.content
            assert pdf_bytes.startswith(b"%PDF-")
            assert len(pdf_bytes) == export_data["byte_size"]

            # Verify multi-page count and exact target mm MediaBox dimensions (280+6 mm x 216+6 mm)
            expected_w_pt = (280.0 + 2 * 3.0) * 72.0 / 25.4
            expected_h_pt = (216.0 + 2 * 3.0) * 72.0 / 25.4
            media_boxes = re.findall(
                rb"/MediaBox\s*\[\s*0(?:\.0+)?\s+0(?:\.0+)?\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s*\]",
                pdf_bytes,
            )
            assert len(media_boxes) >= 1
            w_pt = float(media_boxes[0][0])
            h_pt = float(media_boxes[0][1])
            assert abs(w_pt - expected_w_pt) < 0.75
            assert abs(h_pt - expected_h_pt) < 0.75

            page_objs = re.findall(rb"/Type\s*/Page(?![sA-Za-z])", pdf_bytes)
            assert len(page_objs) == export_data["page_count"]
            count_match = re.search(rb"/Count\s+(\d+)", pdf_bytes)
            assert count_match is not None
            assert int(count_match.group(1)) == export_data["page_count"]

            # Reject path traversal on export download endpoint
            traversal_resp = client.get(f"/api/books/{book_id}/exports/..%2F..%2Fcatalog.db")
            assert traversal_resp.status_code in (403, 404)

        # Verify ZERO writes, mtime changes, or hash changes to chmod -R a-w source library
        after_snap = _snapshot_tree(photos_dir)
        assert after_snap == before_snap
    finally:
        _chmod_tree(photos_dir, writable=True)
        db.close()


# ============================================================================
# Gate 2: Pseudonymized Gemini Book Curation (Person_A / Person_B)
# ============================================================================


def test_m5_e2e_pseudonymized_cloud_book_curation(tmp_path: Path) -> None:
    photos_dir = tmp_path / "curate_photos"
    _create_jpeg(photos_dir / "coast_01.jpg", size=(1600, 1200), color=(70, 120, 180))
    _create_jpeg(photos_dir / "coast_02.jpg", size=(1600, 1200), color=(180, 120, 70))

    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    try:
        asset_ids = _ingest_dir(db, cfg, photos_dir, name="Curate Lib")
        assert len(asset_ids) == 2
        a0, a1 = asset_ids

        # Seed real people ("Evie", "Matt") with confirmed face detections & captions
        with db.write_tx() as conn:
            settings_q.patch_settings(conn, {"offline_mode": "false"})
            evie = faces_q.create_person(conn, "Evie")
            matt = faces_q.create_person(conn, "Matt")
            vec_a = np.ones(512, dtype=np.float32)
            vec_a /= np.linalg.norm(vec_a)
            vec_b = np.linspace(0.1, 1.0, 512, dtype=np.float32)
            vec_b /= np.linalg.norm(vec_b)
            f0 = faces_q.upsert_face_detection(
                conn,
                asset_id=a0,
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.3,
                bbox_h=0.3,
                landmarks_5pt=[[0.25, 0.25], [0.45, 0.25], [0.35, 0.35], [0.28, 0.44], [0.42, 0.44]],
                det_score=0.98,
                quality_score=0.92,
                embedding_f32=vec_a.tobytes(),
                cluster_eligible=True,
            )
            f1 = faces_q.upsert_face_detection(
                conn,
                asset_id=a1,
                bbox_x=0.3,
                bbox_y=0.2,
                bbox_w=0.3,
                bbox_h=0.3,
                landmarks_5pt=[[0.35, 0.25], [0.55, 0.25], [0.45, 0.35], [0.38, 0.44], [0.52, 0.44]],
                det_score=0.97,
                quality_score=0.91,
                embedding_f32=vec_b.tobytes(),
                cluster_eligible=True,
            )
            assert f0 > 0 and f1 > 0
            faces_q.assign_face(conn, f0, person_id=evie.id)
            faces_q.assign_face(conn, f1, person_id=matt.id)
            assets_q.update_asset(
                conn, a0, AssetUpdateRequest(user_caption="Evie walking near the pier")
            )
            assets_q.update_asset(
                conn, a1, AssetUpdateRequest(user_caption="Matt photographing the waves")
            )

        set_secret(
            GEMINI_API_KEY_NAME,
            "AIzaSyE2ETESTKEY00000000000000000000999",
            data_dir=cfg.data_dir,
            use_keyring=False,
        )

        transport = _CapturingBookCurateTransport(asset_ids)
        app = create_app(
            config=cfg,
            db=db,
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
            cloud_transport=transport,
        )

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # Create a book to curate
            book_resp = client.post(
                "/api/books",
                headers=headers,
                json={"title": "Family Trip With Evie and Matt"},
            )
            assert book_resp.status_code == 201
            book_id = book_resp.json()["id"]

            # Pre-flight estimate
            est_resp = client.post(
                "/api/cloud/estimate",
                headers=headers,
                json={
                    "operation_type": "cloud_book_curate",
                    "book_id": book_id,
                    "asset_ids": asset_ids,
                    "pseudonymize_people": True,
                },
            )
            assert est_resp.status_code == 200
            est = est_resp.json()
            assert est["operation_type"] == "cloud_book_curate"
            assert est["exif_stripped"] is True
            assert est["offline_mode"] is False
            assert est["api_key_configured"] is True

            # Explicit approve + synchronous execution
            approve_resp = client.post(
                "/api/cloud/approve",
                headers=headers,
                json={
                    "operation_type": "cloud_book_curate",
                    "book_id": book_id,
                    "asset_ids": asset_ids,
                    "pseudonymize_people": True,
                    "user_confirmed": True,
                    "sync_execute": True,
                },
            )
            assert approve_resp.status_code == 200
            assert approve_resp.json()["status"] == "consumed"

            # 1) Verify real person names NEVER left the machine
            assert len(transport.calls) == 1
            sent_prompt = transport.calls[0]["prompt"]
            assert "Evie" not in sent_prompt
            assert "Matt" not in sent_prompt
            assert "Person_A" in sent_prompt
            assert "Person_B" in sent_prompt

            # 2) Verify returned book spreads unmapped Person_A/Person_B back to real names
            curated_resp = client.get(f"/api/books/{book_id}")
            assert curated_resp.status_code == 200
            curated = curated_resp.json()
            assert "Person_A" not in (curated["narrative_arc_summary"] or "")
            assert "Person_B" not in (curated["narrative_arc_summary"] or "")
            assert "Evie" in (curated["narrative_arc_summary"] or "")
            assert "Matt" in (curated["narrative_arc_summary"] or "")
            assert len(curated["spreads"]) == 2

            all_text = " ".join(
                [
                    curated["narrative_arc_summary"] or "",
                    *(s.get("chapter_title") or "" for s in curated["spreads"]),
                    *(s.get("caption") or "" for s in curated["spreads"]),
                    *(
                        sl.get("caption") or ""
                        for s in curated["spreads"]
                        for sl in s.get("slots", [])
                    ),
                ]
            )
            assert "Person_A" not in all_text
            assert "Person_B" not in all_text
            assert "Evie" in all_text
            assert "Matt" in all_text

            # 3) Verify append-only ai_usage_ledger logged the cloud_book_curate call
            ledger_resp = client.get("/api/cloud/ledger")
            assert ledger_resp.status_code == 200
            entries = ledger_resp.json()["entries"]
            curate_entries = [e for e in entries if e["operation_type"] == "cloud_book_curate"]
            assert len(curate_entries) == 1
            assert curate_entries[0]["status"] == "succeeded"
            assert curate_entries[0]["input_tokens"] == 620
            assert curate_entries[0]["output_tokens"] == 280
    finally:
        db.close()


# ============================================================================
# Gate 3: Online Backup (VACUUM INTO + zstd) While Active WAL + Restore Drill
# ============================================================================


def test_m5_e2e_online_backup_wal_restore_and_hybrid_search(tmp_path: Path) -> None:
    cfg, db, app = _make_stack(tmp_path)
    photos_dir = tmp_path / "backup_photos"
    _create_jpeg(photos_dir / "alpine_ridge.jpg", size=(1200, 900), color=(90, 140, 200))
    _create_jpeg(photos_dir / "desert_dunes.jpg", size=(1200, 900), color=(215, 170, 95))

    try:
        asset_ids = _ingest_dir(db, cfg, photos_dir, name="Backup Drill Lib")
        alpine_id, desert_id = asset_ids

        # Seed FTS + 384-d semantic vectors (leaving active uncheckpointed WAL pages)
        alpine_vec = np.zeros(384, dtype=np.float32)
        alpine_vec[0] = 1.0
        desert_vec = np.zeros(384, dtype=np.float32)
        desert_vec[1] = 1.0

        with db.write_tx() as conn:
            assets_q.update_asset(
                conn,
                alpine_id,
                AssetUpdateRequest(
                    rating=5, flag="pick", user_caption="Alpine glacier summit sunrise"
                ),
            )
            assets_q.update_asset(
                conn,
                desert_id,
                AssetUpdateRequest(rating=4, user_caption="Golden sand dunes at dusk"),
            )
            search_q.upsert_text_embedding(
                conn,
                asset_id=alpine_id,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=alpine_vec.tobytes(),
                doc_sha256="alpine_sha256_v1",
                library_id=1,
                captured_year=2025,
                media_type="photo",
            )
            search_q.upsert_text_embedding(
                conn,
                asset_id=desert_id,
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=desert_vec.tobytes(),
                doc_sha256="desert_sha256_v1",
                library_id=1,
                captured_year=2025,
                media_type="photo",
            )

        # Keep an open reader snapshot + perform another WAL write so WAL is live during backup
        with db.read_conn() as _pinned_reader:
            with db.write_tx() as conn:
                assets_q.update_asset(
                    conn,
                    alpine_id,
                    AssetUpdateRequest(
                        user_caption="Alpine glacier summit sunrise with fresh snow"
                    ),
                )

            wal_path = Path(f"{cfg.catalog_db_path}-wal")
            assert wal_path.exists() and wal_path.stat().st_size > 0

            with TestClient(app) as client:
                csrf = client.get("/api/bootstrap").json()["csrf_token"]
                backup_resp = client.post("/api/ops/backup", headers={CSRF_HEADER: csrf})
                assert backup_resp.status_code == 200
                backup_data = backup_resp.json()

        backup_file = Path(backup_data["backup_path"])
        assert backup_file.is_file()
        assert backup_data["compressed_bytes"] > 0
        assert backup_data["uncompressed_bytes"] > 0
        assert backup_file.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"

        # Restore into a fresh temporary SQLite file
        restored_db_path = tmp_path / "restored" / "catalog_restored.db"
        restore_backup_to_path(backup_file, restored_db_path)
        assert restored_db_path.is_file()

        restored_db = Database(restored_db_path)
        try:
            with restored_db.read_conn() as rconn:
                ic = rconn.execute("PRAGMA integrity_check").fetchall()
                assert [str(r[0]) for r in ic] == ["ok"]

                # Execute real hybrid_search (FTS5 + sqlite-vec RRF) on restored catalog
                search_q.clear_vector_cache()
                sr = search_q.hybrid_search(
                    rconn,
                    q="alpine glacier",
                    mode="hybrid",
                    query_vector=alpine_vec.tobytes(),
                    limit=10,
                )
                assert sr.mode == "hybrid"
                assert sr.total_count >= 1
                assert sr.items[0].id == alpine_id
                assert sr.items[0].keyword_rank == 1
                assert sr.items[0].semantic_rank == 1
                assert "fresh snow" in (sr.items[0].snippet or "")
        finally:
            restored_db.close()
    finally:
        db.close()


# ============================================================================
# Gate 4: Ops Verify, Dead-Letter Retry, Non-Secret Settings & Headless CLI
# ============================================================================


def test_m5_e2e_ops_health_dead_letter_non_secret_settings_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg, db, app = _make_stack(tmp_path)
    photos_dir = tmp_path / "cli_photos"
    _create_jpeg(photos_dir / "hero_print.jpg", size=(3000, 2250), color=(40, 125, 90))
    secret_sentinel = "AIzaSySUPERSECRET_NEVER_EXPORT_9999"

    try:
        asset_ids = _ingest_dir(db, cfg, photos_dir, name="CLI Lib")
        asset_id = asset_ids[0]

        # Seed a dead-letter job for ops verify & dead-letter retry gate
        with db.write_tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO jobs (lane, job_type, dedupe_key, status, attempts, max_attempts, error_code, last_error)
                VALUES ('vlm_local', 'vlm_tag', 'e2e_dl_1', 'dead_letter', 3, 3, 'VLM_TIMEOUT', 'simulated timeout')
                """
            )
            dl_job_id = int(cur.lastrowid)

        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1) Store Gemini API key write-only & verify GET /api/settings/export NEVER leaks it
            key_resp = client.put(
                "/api/settings/secrets/gemini-api-key",
                headers=headers,
                json={"api_key": secret_sentinel},
            )
            assert key_resp.status_code == 200
            assert key_resp.json()["configured"] is True
            assert secret_sentinel not in key_resp.text

            export_settings_resp = client.get("/api/settings/export")
            assert export_settings_resp.status_code == 200
            assert secret_sentinel not in export_settings_resp.text
            exported_payload = export_settings_resp.json()
            assert "gemini_api_key" in exported_payload["excluded_secrets"]
            assert all(
                "api_key" not in k.lower() and "secret" not in k.lower()
                for k in exported_payload["settings"]
            )

            # Import non-secret settings + attempt secret key injection (must be ignored)
            import_resp = client.post(
                "/api/settings/import",
                headers=headers,
                json={
                    "settings": {
                        "backup_keep_daily": "10",
                        "gemini_api_key": "SHOULD_NEVER_BE_STORED_IN_DB",
                    }
                },
            )
            assert import_resp.status_code == 200
            assert import_resp.json()["imported_count"] >= 1
            with db.read_conn() as conn:
                assert settings_q.get_setting(conn, "backup_keep_daily") == "10"
                assert settings_q.get_setting(conn, "gemini_api_key") is None

            # 2) Verify POST /api/ops/verify & GET /api/pipeline/status (system_health)
            verify_resp = client.post("/api/ops/verify", headers=headers)
            assert verify_resp.status_code == 200
            verify_data = verify_resp.json()
            assert verify_data["ok"] is True
            assert verify_data["integrity_status"] == "ok"
            assert verify_data["schema_version"] == 5
            assert verify_data["dead_letter_count"] == 1

            status_resp = client.get("/api/pipeline/status")
            assert status_resp.status_code == 200
            sys_health = status_resp.json()["system_health"]
            assert sys_health is not None
            assert isinstance(sys_health["on_ac_power"], bool)
            assert sys_health["disk_free_gib"] >= 0.0

            # 3) Verify GET /api/pipeline/dead-letter + POST /api/pipeline/jobs/{id}/retry
            dl_resp = client.get("/api/pipeline/dead-letter?limit=50")
            assert dl_resp.status_code == 200
            dl_items = dl_resp.json()["items"]
            assert any(item["id"] == dl_job_id and item["error_code"] == "VLM_TIMEOUT" for item in dl_items)

            retry_resp = client.post(f"/api/pipeline/jobs/{dl_job_id}/retry", headers=headers)
            assert retry_resp.status_code == 200
            assert retry_resp.json() == {"ok": True}

            dl_after = client.get("/api/pipeline/dead-letter?limit=50").json()["items"]
            assert all(item["id"] != dl_job_id for item in dl_after)

            # Create a populated book for CLI export-book check
            book_id = client.post(
                "/api/books",
                headers=headers,
                json={"title": "CLI Export Book"},
            ).json()["id"]
            s_resp = client.post(
                f"/api/books/{book_id}/spreads",
                headers=headers,
                json={"template": "1up_full_bleed", "chapter_title": "CLI Page"},
            ).json()
            spread_id = s_resp["spreads"][-1]["id"]
            client.put(
                f"/api/books/{book_id}/spreads/{spread_id}/slots",
                headers=headers,
                json={"slot_index": 0, "asset_id": asset_id, "caption": "CLI hero photo"},
            )

        # 4) Run headless CLI commands: backup --json, verify --json, export-book --json
        monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(cfg.data_dir))
        monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cfg.cache_dir))
        monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(cfg.config_dir))

        runner = CliRunner()

        cli_backup = runner.invoke(cli_app, ["backup", "--json"])
        assert cli_backup.exit_code == 0, cli_backup.output
        cli_backup_json = json.loads(cli_backup.stdout)
        assert Path(cli_backup_json["backup_path"]).is_file()
        assert cli_backup_json["compressed_bytes"] > 0

        cli_verify = runner.invoke(cli_app, ["verify", "--json"])
        assert cli_verify.exit_code == 0, cli_verify.output
        cli_verify_json = json.loads(cli_verify.stdout)
        assert cli_verify_json["ok"] is True
        assert cli_verify_json["integrity_status"] == "ok"
        assert cli_verify_json["dead_letter_count"] == 0

        cli_export = runner.invoke(cli_app, ["export-book", str(book_id), "--json"])
        assert cli_export.exit_code == 0, cli_export.output
        cli_export_json = json.loads(cli_export.stdout)
        assert cli_export_json["book_id"] == book_id
        assert cli_export_json["format"] == "pdf"
        assert cli_export_json["page_count"] >= 1
        exported_pdf = Path(cli_export_json["output_path"])
        assert exported_pdf.is_file()
        assert exported_pdf.read_bytes().startswith(b"%PDF-")
    finally:
        db.close()
