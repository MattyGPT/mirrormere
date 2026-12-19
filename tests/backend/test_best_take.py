"""Backend tests for Multi-Photo Duplicate Groups, Pick Best & Best Take Synthesis (Migration 0006)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from PIL.TiffImagePlugin import IFDRational

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig, get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse
from mirrormere.worker.queue import run_worker_once


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _create_gps_jpeg(
    path: Path,
    *,
    size: tuple[int, int] = (2800, 2100),
    color: tuple[int, int, int] = (60, 120, 180),
) -> Path:
    """Create a synthetic >2560px JPEG with rich EXIF & GPS metadata."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([80, 80, size[0] - 80, size[1] - 80], outline=(245, 220, 130), width=10)
    draw.ellipse(
        [size[0] // 3, size[1] // 3, (size[0] * 2) // 3, (size[1] * 2) // 3],
        fill=(220, 155, 105),
    )

    exif = Image.Exif()
    exif[0x010F] = "Leica"
    exif[0x0110] = "Q3"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x9003] = "2026:08:15 16:30:00"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (IFDRational(46, 1), IFDRational(32, 1), IFDRational(1500, 100))
    gps_ifd[3] = "E"
    gps_ifd[4] = (IFDRational(7, 1), IFDRational(57, 1), IFDRational(4200, 100))

    img.save(path, format="JPEG", quality=90, exif=exif.tobytes())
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


def _insert_photo_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    file_size: int,
    width: int = 2800,
    height: int = 2100,
    captured_at: str = "2026-08-15T16:30:00.000Z",
    rating: int = 0,
    sharpness_score: float | None = 50.0,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    row = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, sharpness_score
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', ?, 1755275400000000000,
                ?, ?, ?, ?, 2026, 8, 15, ?, ?)
        RETURNING id
        """,
        (
            lib_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext.lower(),
            file_size,
            width,
            height,
            round(width / height, 4),
            captured_at,
            rating,
            sharpness_score,
        ),
    ).fetchone()
    return int(row["id"])


class _CapturingBestTakeTransport:
    """Mock CloudTransport capturing all uploaded multi-frame buffers for EXIF & order verification."""

    def __init__(self) -> None:
        buf = io.BytesIO()
        img = Image.new("RGB", (1280, 960), color=(42, 152, 118))
        ImageDraw.Draw(img).rectangle([32, 32, 1248, 928], outline=(255, 255, 255), width=8)
        img.save(buf, format="PNG")
        self.png_bytes = buf.getvalue()
        self.synthesis_calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        return CloudJsonResponse(data={}, input_tokens=100, output_tokens=50)

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse:
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=1280,
            height=960,
            input_tokens=1200,
            output_tokens=180,
        )

    def generate_image_synthesis(
        self,
        *,
        model_id: str,
        instruction: str,
        images: list[tuple[bytes, str]],
        output_resolution: str = "2K",
    ) -> CloudImageResponse:
        self.synthesis_calls.append(
            {
                "model_id": model_id,
                "instruction": instruction,
                "images": list(images),
                "output_resolution": output_resolution,
            }
        )
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=1280,
            height=960,
            input_tokens=6800,
            output_tokens=240,
            image_tokens=1024,
            http_status=200,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "gemini-nano-banana-3",
                "display_name": "Nano Banana 3",
                "supports_vision": True,
                "supports_image_gen": True,
            }
        ]

    def test_key(self) -> tuple[bool, str]:
        return True, "Gemini API key verified"


def test_migration_0006_upgrade_preserves_rows_and_append_only_triggers(tmp_path: Path) -> None:
    """Verify 0001..0005 -> 0006 upgrade with VACUUM INTO backup, populated rows, and ledger triggers."""
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    for name in (
        "0001_initial_schema.sql",
        "0002_milestone2_search_org.sql",
        "0003_milestone3_faces.sql",
        "0004_milestone4_edits_cloud.sql",
        "0005_milestone5_books_ops.sql",
    ):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2, 3, 4, 5]
        assert r1.current_version == 5
        assert r1.backup_path is None

        # Populate existing rows across ai_approvals, ai_usage_ledger, asset_variants, and jobs
        # BEFORE upgrading to 0006 to prove FK-safe table rebuilds preserve all data!
        conn.execute("BEGIN IMMEDIATE")
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES ('Test', '/tmp/test_lib') RETURNING id"
            ).fetchone()["id"]
        )
        aid = _insert_photo_asset(conn, lib_id, rel_path="2026/IMG_001.jpg", file_size=500_000)
        ap_id = int(
            conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, model_id, asset_count,
                    asset_ids_json, estimated_cost_usd, max_budget_usd, status
                )
                VALUES ('asset', 'cloud_cleanup_nano', 'gemini-nano-banana-3', 1, ?, 0.04, 0.08, 'consumed')
                RETURNING id
                """,
                (f"[{aid}]",),
            ).fetchone()["id"]
        )
        ledger_id = int(
            conn.execute(
                """
                INSERT INTO ai_usage_ledger (
                    approval_id, asset_id, provider, model_id, operation_type,
                    estimated_cost_usd, status
                )
                VALUES (?, ?, 'gemini', 'gemini-nano-banana-3', 'cloud_cleanup_nano', 0.04, 'succeeded')
                RETURNING id
                """,
                (ap_id, aid),
            ).fetchone()["id"]
        )
        var_id = int(
            conn.execute(
                """
                INSERT INTO asset_variants (
                    asset_id, variant_type, approval_id, usage_ledger_id, model_id,
                    rel_path, format, width, height, byte_size, sha256, status, is_active
                )
                VALUES (?, 'generative_cleanup', ?, ?, 'gemini-nano-banana-3',
                        'aa/existing.png', 'png', 1024, 768, 123456, ?, 'accepted', 1)
                RETURNING id
                """,
                (aid, ap_id, ledger_id, "b" * 64),
            ).fetchone()["id"]
        )
        job_id = int(
            conn.execute(
                """
                INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key, status)
                VALUES ('cloud_optin', 'cloud_cleanup_nano', ?, ?, 'cloud_cleanup_nano:pre_v6', 'succeeded')
                RETURNING id
                """,
                (aid, ap_id),
            ).fetchone()["id"]
        )
        conn.execute("COMMIT")

        # Upgrade 0005 -> 0006
        (migs_dir / "0006_best_take_synthesis.sql").write_text(
            (real_migs / "0006_best_take_synthesis.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [6]
        assert r2.current_version == 6
        assert r2.backup_path is not None and r2.backup_path.is_file()

        # Verify PRAGMA foreign_keys restored and zero FK violations
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # Verify all pre-existing rows survived intact
        assert conn.execute("SELECT id FROM ai_approvals WHERE id = ?", (ap_id,)).fetchone() is not None
        assert conn.execute("SELECT id FROM ai_usage_ledger WHERE id = ?", (ledger_id,)).fetchone() is not None
        assert conn.execute("SELECT id FROM asset_variants WHERE id = ?", (var_id,)).fetchone() is not None
        assert conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone() is not None

        # Verify source_asset_ids_json column exists on asset_variants
        var_cols = {r["name"] for r in conn.execute("PRAGMA table_info(asset_variants)").fetchall()}
        assert "source_asset_ids_json" in var_cols

        # Verify append-only triggers on ai_usage_ledger are still active
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE ai_usage_ledger SET status = 'failed' WHERE id = ?", (ledger_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

        # Verify new CHECK values are accepted and guardrail CHECKs still enforce approval_id
        synth_ap_id = int(
            conn.execute(
                """
                INSERT INTO ai_approvals (
                    scope_type, operation_type, model_id, asset_count,
                    asset_ids_json, estimated_cost_usd, max_budget_usd, status
                )
                VALUES ('batch', 'cloud_synthesize_best', 'gemini-nano-banana-3', 2, '[1,2]', 0.06, 0.1, 'approved')
                RETURNING id
                """
            ).fetchone()["id"]
        )
        conn.execute(
            """
            INSERT INTO jobs (lane, job_type, asset_id, approval_id, dedupe_key)
            VALUES ('cloud_optin', 'cloud_synthesize_best', ?, ?, 'cloud_synthesize_best:test')
            """,
            (aid, synth_ap_id),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO asset_variants (
                    asset_id, variant_type, approval_id, rel_path, format,
                    width, height, byte_size, sha256, status
                )
                VALUES (?, 'best_take_synthesis', NULL, 'bb/illegal.png', 'png', 640, 480, 100, ?, 'accepted')
                """,
                (aid, "c" * 64),
            )

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 6
    finally:
        conn.close()


def test_duplicate_groups_connected_components_ranking_and_pick_best(tmp_path: Path) -> None:
    """Verify 3-photo union-find group, recommended-best ranking, face_count, and non-destructive pick-best."""
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 6 in res.applied_versions

    photos_dir = tmp_path / "photos_ro"
    p1 = _create_gps_jpeg(photos_dir / "shoot" / "shot_01.jpg", size=(1600, 1200), color=(70, 90, 140))
    p2 = _create_gps_jpeg(photos_dir / "shoot" / "shot_02.jpg", size=(1600, 1200), color=(72, 92, 142))
    p3 = _create_gps_jpeg(photos_dir / "shoot" / "shot_03.jpg", size=(1600, 1200), color=(74, 94, 144))
    orig_hashes = {p: _sha256_file(p) for p in (p1, p2, p3)}

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("ShootRO", str(photos_dir.resolve())),
            ).fetchone()["id"]
        )
        a1 = _insert_photo_asset(
            conn,
            lib_id,
            rel_path="shoot/shot_01.jpg",
            file_size=p1.stat().st_size,
            width=1600,
            height=1200,
            captured_at="2026-08-15T16:30:01.000Z",
            rating=0,
            sharpness_score=42.5,
        )
        a2 = _insert_photo_asset(
            conn,
            lib_id,
            rel_path="shoot/shot_02.jpg",
            file_size=p2.stat().st_size,
            width=1600,
            height=1200,
            captured_at="2026-08-15T16:30:02.000Z",
            rating=0,
            sharpness_score=91.2,  # sharpest -> recommended best!
        )
        a3 = _insert_photo_asset(
            conn,
            lib_id,
            rel_path="shoot/shot_03.jpg",
            file_size=p3.stat().st_size,
            width=1600,
            height=1200,
            captured_at="2026-08-15T16:30:03.000Z",
            rating=0,
            sharpness_score=61.0,
        )

        # Chain pairs (a1, a2) and (a2, a3) -> should merge into ONE 3-photo connected component!
        conn.execute(
            """
            INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, distance, similarity_score)
            VALUES (?, ?, 'near_duplicate', 3.0, 0.95),
                   (?, ?, 'near_duplicate', 5.0, 0.91)
            """,
            (a1, a2, a2, a3),
        )

        # Add 2 valid face detections + 1 ignored_non_face on a2
        mc_id = int(
            conn.execute(
                """
                INSERT INTO ai_model_configs (provider, model_id, task_type)
                VALUES ('onnx_local', 'buffalo_l', 'face_embed')
                RETURNING id
                """
            ).fetchone()["id"]
        )
        zero_emb = b"\x00" * 2048
        for state in ("user_confirmed", "unassigned", "ignored_non_face"):
            conn.execute(
                """
                INSERT INTO face_detections (
                    asset_id, model_config_id, bbox_x, bbox_y, bbox_w, bbox_h,
                    landmarks_5pt_json, det_score, quality_score, embedding_f32, assignment_state
                )
                VALUES (?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.95, 0.85, ?, ?)
                """,
                (a2, mc_id, zero_emb, state),
            )

    # Lock source library directory read-only (chmod -R a-w)
    _chmod_tree(photos_dir, writable=False)
    try:
        app = create_app(db=db, config=cfg, use_keyring=False)
        with TestClient(app) as client:
            boot = client.get("/api/bootstrap").json()
            headers = {CSRF_HEADER: boot["csrf_token"]}

            grp_resp = client.get("/api/duplicates/groups?type=all&limit=30&offset=0")
            assert grp_resp.status_code == 200
            payload = grp_resp.json()
            assert payload["total_count"] == 1
            assert len(payload["items"]) == 1

            group = payload["items"][0]
            assert group["group_type"] == "near"
            assert group["min_distance"] == 3.0
            assert group["recommended_best_id"] == a2
            assert len(group["pair_ids"]) == 2
            assert len(group["members"]) == 3
            assert group["existing_synthesized_variants"] == []

            by_id = {m["id"]: m for m in group["members"]}
            assert by_id[a2]["is_recommended"] is True
            assert by_id[a2]["recommended_reason"] == "Sharpest focus"
            assert by_id[a2]["face_count"] == 2  # excludes ignored_non_face
            assert by_id[a1]["is_recommended"] is False
            assert by_id[a1]["face_count"] == 0

            # Pick best non-destructively (hide_others=True, mark_pick=True)
            pick_resp = client.post(
                "/api/duplicates/groups/pick-best",
                json={
                    "asset_ids": [a1, a2, a3],
                    "best_asset_id": a2,
                    "hide_others": True,
                    "mark_pick": True,
                },
                headers=headers,
            )
            assert pick_resp.status_code == 200
            pdata = pick_resp.json()
            assert pdata["best_asset_id"] == a2
            assert set(pdata["hidden_asset_ids"]) == {a1, a3}
            assert pdata["resolved_pair_count"] == 2

            # Unresolved groups should now be empty; include_resolved=true still lists it
            after_resp = client.get("/api/duplicates/groups?type=all")
            assert after_resp.status_code == 200
            assert after_resp.json()["total_count"] == 0

            incl_resp = client.get("/api/duplicates/groups?type=all&include_resolved=true")
            assert incl_resp.status_code == 200
            assert incl_resp.json()["total_count"] == 1

        # Verify DB state & zero disk modification on read-only source files
        with db.read_conn() as rconn:
            states = {
                int(r["id"]): (str(r["status"]), str(r["flag"]))
                for r in rconn.execute("SELECT id, status, flag FROM assets").fetchall()
            }
            assert states[a2] == ("active", "pick")
            assert states[a1][0] == "hidden_in_app"
            assert states[a3][0] == "hidden_in_app"

        for p, expected_hash in orig_hashes.items():
            assert p.is_file()
            assert _sha256_file(p) == expected_hash
    finally:
        _chmod_tree(photos_dir, writable=True)
        db.close()


def test_best_take_synthesis_e2e_exif_stripped_and_guardrails(tmp_path: Path) -> None:
    """Verify cloud_synthesize_best estimate, guardrails, sync_execute, 0-EXIF uploads, PNG variant, and async queue."""
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate(backups_dir=cfg.backups_dir)
    assert 6 in res.applied_versions

    photos_dir = tmp_path / "photos_ro"
    p1 = _create_gps_jpeg(photos_dir / "family" / "frame_1.jpg", size=(2800, 2100), color=(200, 40, 40))
    p2 = _create_gps_jpeg(photos_dir / "family" / "frame_2.jpg", size=(2800, 2100), color=(40, 190, 40))
    p3 = _create_gps_jpeg(photos_dir / "family" / "frame_3.jpg", size=(2800, 2100), color=(40, 60, 200))
    orig_hashes = {p: _sha256_file(p) for p in (p1, p2, p3)}

    # Confirm source JPEGs genuinely carry GPS & Camera EXIF before stripping
    src_meta = _exiftool_json(p2)
    assert any("GPS" in k for k in src_meta)
    assert any("Make" in k for k in src_meta)

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("FamilyRO", str(photos_dir.resolve())),
            ).fetchone()["id"]
        )
        a1 = _insert_photo_asset(conn, lib_id, rel_path="family/frame_1.jpg", file_size=p1.stat().st_size)
        a2 = _insert_photo_asset(conn, lib_id, rel_path="family/frame_2.jpg", file_size=p2.stat().st_size)
        a3 = _insert_photo_asset(conn, lib_id, rel_path="family/frame_3.jpg", file_size=p3.stat().st_size)

        # Link as near-duplicate group so we can also verify existing_synthesized_variants hydration!
        conn.execute(
            """
            INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, distance)
            VALUES (?, ?, 'near_duplicate', 2.0),
                   (?, ?, 'near_duplicate', 4.0)
            """,
            (a1, a2, a2, a3),
        )
        settings_q.patch_settings(conn, {"offline_mode": "false", "cloud_monthly_budget_usd": "10.0"})

    set_secret(GEMINI_API_KEY_NAME, "AIzaSyBestTakeTestSecretKey", data_dir=cfg.data_dir, use_keyring=False)

    transport = _CapturingBestTakeTransport()
    _chmod_tree(photos_dir, writable=False)
    try:
        app = create_app(db=db, config=cfg, use_keyring=False)
        app.state.cloud_transport = transport

        with TestClient(app) as client:
            boot = client.get("/api/bootstrap").json()
            headers = {CSRF_HEADER: boot["csrf_token"]}

            # 1. Guardrail: <2 frames or >6 frames rejected with 400
            r_too_few = client.post(
                "/api/cloud/estimate",
                json={"operation_type": "cloud_synthesize_best", "asset_ids": [a1]},
                headers=headers,
            )
            assert r_too_few.status_code == 400

            r_too_many = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [1, 2, 3, 4, 5, 6, 7],
                },
                headers=headers,
            )
            assert r_too_many.status_code == 400

            # 2. Estimate pricing for 1K, 2K, 4K tiers
            est_1k = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [a1, a2, a3],
                    "base_asset_id": a2,
                    "output_resolution": "1K",
                },
                headers=headers,
            )
            assert est_1k.status_code == 200
            d1k = est_1k.json()
            assert d1k["model_id"] == "gemini-nano-banana-3"
            assert d1k["max_proxy_long_edge"] <= 2560
            assert d1k["exif_stripped"] is True
            assert d1k["estimated_cost_usd"] > 0.0336

            est_2k = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [a1, a2, a3],
                    "base_asset_id": a2,
                    "output_resolution": "2K",
                    "instruction": "Everyone smiling with eyes open",
                },
                headers=headers,
            )
            assert est_2k.status_code == 200
            d2k = est_2k.json()
            assert d2k["estimated_cost_usd"] > 0.0504
            assert d2k["max_proxy_long_edge"] <= 2560

            est_4k = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [a1, a2, a3],
                    "base_asset_id": a2,
                    "output_resolution": "4K",
                },
                headers=headers,
            )
            assert est_4k.status_code == 200
            assert est_4k.json()["estimated_cost_usd"] > 0.1130

            # 3. Approve + sync_execute=True -> runs synthesis and returns variant_id & variant_url!
            approve_resp = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [a1, a2, a3],
                    "base_asset_id": a2,
                    "output_resolution": "2K",
                    "instruction": "Everyone smiling with eyes open",
                    "user_confirmed": True,
                    "sync_execute": True,
                },
                headers=headers,
            )
            assert approve_resp.status_code == 200
            ap_data = approve_resp.json()
            assert ap_data["status"] == "consumed"
            assert ap_data["variant_id"] is not None
            variant_id = int(ap_data["variant_id"])
            assert ap_data["variant_url"] == f"/media/variant/{variant_id}"

            # 4. Verify mocked transport received ALL 3 frames with 0-EXIF & <= 2560px via real exiftool!
            assert len(transport.synthesis_calls) == 1
            call = transport.synthesis_calls[0]
            assert call["model_id"] == "gemini-nano-banana-3"
            assert call["output_resolution"] == "2K"
            assert len(call["images"]) == 3

            for idx, (img_bytes, mime) in enumerate(call["images"]):
                assert mime == "image/jpeg"
                probe_path = tmp_path / f"uploaded_frame_{idx}.jpg"
                probe_path.write_bytes(img_bytes)
                with Image.open(io.BytesIO(img_bytes)) as im:
                    assert max(im.size) <= 2560
                    if idx == 0:
                        # Frame 0 MUST be base_asset_id (a2, green background)
                        r_px, g_px, b_px = im.getpixel((10, 10))
                        assert g_px > r_px + 50 and g_px > b_px + 50
                meta = _exiftool_json(probe_path)
                forbidden_keys = [
                    k
                    for k in meta
                    if any(tag in k for tag in ("GPS", "Make", "Model", "DateTimeOriginal", "CreateDate"))
                ]
                assert forbidden_keys == [], f"EXIF leaked in uploaded frame {idx}: {forbidden_keys}"

            # 5. Verify lossless PNG saved under DATA_DIR/variants/ and served via GET /media/variant/{id}
            var_resp = client.get(f"/media/variant/{variant_id}")
            assert var_resp.status_code == 200
            assert var_resp.headers["content-type"].startswith("image/png")
            assert var_resp.content[:8] == b"\x89PNG\r\n\x1a\n"

            with db.read_conn() as rconn:
                v_out = ec_q.get_asset_variant(rconn, variant_id)
                assert v_out is not None
                assert v_out.variant_type == "best_take_synthesis"
                assert v_out.asset_id == a2
                assert v_out.source_asset_ids == [a2, a1, a3]
                variant_disk_path = cfg.variants_dir / v_out.rel_path
                assert variant_disk_path.is_file()

            # 6. Verify existing_synthesized_variants appears on GET /api/duplicates/groups
            groups_resp = client.get("/api/duplicates/groups?type=all")
            assert groups_resp.status_code == 200
            g0 = groups_resp.json()["items"][0]
            assert len(g0["existing_synthesized_variants"]) == 1
            sv = g0["existing_synthesized_variants"][0]
            assert sv["id"] == variant_id
            assert sv["variant_type"] == "best_take_synthesis"
            assert sv["source_asset_ids"] == [a2, a1, a3]
            assert sv["variant_url"] == f"/media/variant/{variant_id}"

            # 7. Verify ai_usage_ledger recorded the succeeded cloud_synthesize_best call
            ledger_resp = client.get("/api/cloud/ledger")
            assert ledger_resp.status_code == 200
            ledger = ledger_resp.json()
            assert ledger["total_calls"] == 1
            assert ledger["entries"][0]["operation_type"] == "cloud_synthesize_best"
            assert ledger["entries"][0]["status"] == "succeeded"

            # 8. Also verify async queue dispatch via worker/queue.py (sync_execute=False)
            async_resp = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_synthesize_best",
                    "asset_ids": [a1, a3],
                    "base_asset_id": a1,
                    "output_resolution": "1K",
                    "user_confirmed": True,
                    "sync_execute": False,
                },
                headers=headers,
            )
            assert async_resp.status_code == 200
            assert async_resp.json()["status"] == "approved"

            processed = run_worker_once(
                db,
                cfg,
                lanes=("cloud_optin",),
                cloud_transport=transport,
            )
            assert processed == 1
            assert len(transport.synthesis_calls) == 2

        # 9. Verify all 3 original files on disk remain 100% untouched!
        for p, expected_hash in orig_hashes.items():
            assert p.is_file()
            assert _sha256_file(p) == expected_hash
    finally:
        _chmod_tree(photos_dir, writable=True)
        db.close()
