"""Sprint 2C Wave 2 REST API, Tailscale Bearer Auth & CLI tests."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from mirrormere import cli
from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.models import CollectionCreate, ParametricRecipe
from mirrormere.secrets import GEMINI_API_KEY_NAME, ensure_or_rotate_bearer_token, set_secret


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_app(
    tmp_path: Path,
    *,
    bearer_token: str | None = None,
    static_dir: Path | None = None,
    pet_engine: Any | None = None,
    visual_image_embedder: Any | None = None,
    cloud_transport: Any | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        bearer_token=bearer_token,
        static_dir=static_dir,
        pet_engine=pet_engine,
        visual_image_embedder=visual_image_embedder,
        cloud_transport=cloud_transport,
    )
    return app, cfg, db


def _write_test_jpeg(path: Path, size: tuple[int, int] = (320, 240), color: tuple[int, int, int] = (90, 130, 175)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color)
    img.save(path, format="JPEG", quality=90)
    return path


def _insert_library(db: Database, root_path: Path, name: str = "Main") -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    with db.write_tx() as conn:
        row = conn.execute(
            "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
            (name, str(root_path)),
        ).fetchone()
    return int(row["id"])


def _insert_asset(
    db: Database,
    library_id: int,
    *,
    rel_path: str,
    width: int = 1600,
    height: int = 1200,
    captured_at_utc: str = "2026-06-15T12:00:00.000Z",
    year: int = 2026,
    month: int = 6,
    day: int = 15,
    rating: int = 0,
    flag: str = "none",
    has_faces: int = 0,
    user_caption: str | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")
    aspect = round(width / height, 4) if height > 0 else 1.0
    with db.write_tx() as conn:
        row = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, flag, has_faces, user_caption, status
            )
            VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 20480, 1,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
            RETURNING id
            """,
            (
                library_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext,
                width,
                height,
                aspect,
                captured_at_utc,
                year,
                month,
                day,
                rating,
                flag,
                has_faces,
                user_caption,
            ),
        ).fetchone()
    return int(row["id"])


def _unit_vec(seed: int, dim: int = 512) -> bytes:
    rng = np.random.default_rng(seed)
    vec = rng.normal(0.0, 1.0, size=(dim,)).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec.tobytes()


def test_darkroom_briefing_endpoint(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    lib_id = _insert_library(db, tmp_path / "photos")

    now = datetime.now(UTC)
    a_burst1 = _insert_asset(db, lib_id, rel_path="burst1.jpg", rating=4, flag="pick")
    a_burst2 = _insert_asset(db, lib_id, rel_path="burst2.jpg", rating=2)
    a_rescue = _insert_asset(
        db,
        lib_id,
        rel_path="old_family.jpg",
        width=1024,
        height=768,
        captured_at_utc="2008-05-10T10:00:00.000Z",
        year=2008,
        month=5,
        day=10,
        rating=5,
        has_faces=1,
    )
    _insert_asset(
        db,
        lib_id,
        rel_path="otd.jpg",
        captured_at_utc=f"{now.year - 2:04d}-{now.month:02d}-{now.day:02d}T11:00:00.000Z",
        year=now.year - 2,
        month=now.month,
        day=now.day,
    )

    with db.write_tx() as conn:
        bg_row = conn.execute(
            """
            INSERT INTO burst_groups (
                library_id, representative_asset_id, best_asset_id,
                started_at_utc, ended_at_utc, frame_count
            )
            VALUES (?, ?, ?, '2026-06-15T12:00:00.000Z', '2026-06-15T12:00:02.000Z', 2)
            RETURNING id
            """,
            (lib_id, a_burst1, a_burst1),
        ).fetchone()
        bg_id = int(bg_row["id"])
        conn.execute("UPDATE assets SET burst_group_id = ? WHERE id IN (?, ?)", (bg_id, a_burst1, a_burst2))

        conn.execute(
            """
            INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type, similarity_score, resolved_state, status)
            VALUES (?, ?, 'near_duplicate', 0.96, 'unresolved', 'active')
            """,
            (a_burst1, a_burst2),
        )

    with TestClient(app) as client:
        resp = client.get("/api/briefing")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_assets"] == 4
        assert any(item["id"] == a_burst1 for item in data["recent_burst_keepers"])
        assert any(item["id"] == a_rescue for item in data["archival_rescue_candidates"])
        assert data["on_this_day_count"] >= 1
        assert data["pending_duplicate_groups"] == 1
        assert isinstance(data["unnamed_clusters"], int)

    db.close()


def test_taste_profile_and_predict_with_locked_sliders(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    lib_id = _insert_library(db, tmp_path / "photos")

    with TestClient(app) as client:
        boot = client.get("/api/bootstrap").json()
        csrf = boot["csrf_token"]

        # Empty catalog: taste profile not ready yet
        empty_prof = client.get("/api/taste/profile")
        assert empty_prof.status_code == 200
        assert empty_prof.json()["ready"] is False
        assert empty_prof.json()["edit_count"] == 0

        # Missing asset -> 404
        missing_pred = client.post(
            "/api/assets/999999/taste/predict",
            headers={CSRF_HEADER: csrf},
            json={},
        )
        assert missing_pred.status_code == 404

    # Seed 4 accepted edit stacks + embeddings
    edit_asset_ids: list[int] = []
    for idx in range(4):
        aid = _insert_asset(db, lib_id, rel_path=f"edited_{idx}.jpg")
        edit_asset_ids.append(aid)
        recipe = ParametricRecipe(
            exposure_ev=0.35 + idx * 0.05,
            contrast=14 + idx,
            highlights=-22,
            shadows=12,
            temp_shift=6,
            vibrance=8,
        )
        with db.write_tx() as conn:
            edits_q.save_edit_stack(conn, aid, recipe, source="user")
            conn.execute(
                """
                INSERT INTO vec_image_embeddings (asset_id, library_id, captured_year, media_type, embedding)
                VALUES (?, ?, 2026, 'photo', ?)
                """,
                (aid, lib_id, _unit_vec(100 + idx)),
            )

    target_id = _insert_asset(db, lib_id, rel_path="target.jpg")
    with db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO vec_image_embeddings (asset_id, library_id, captured_year, media_type, embedding)
            VALUES (?, ?, 2026, 'photo', ?)
            """,
            (target_id, lib_id, _unit_vec(100)),
        )

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        prof_resp = client.get("/api/taste/profile")
        assert prof_resp.status_code == 200
        prof = prof_resp.json()
        assert prof["ready"] is True
        assert prof["edit_count"] == 4
        assert prof["median_recipe"] is not None
        assert prof["style_summary"]

        current = ParametricRecipe(exposure_ev=-0.4, contrast=30, highlights=0, shadows=0).model_dump()
        pred_resp = client.post(
            f"/api/assets/{target_id}/taste/predict",
            headers={CSRF_HEADER: csrf},
            json={
                "locked_sliders": ["exposure_ev", "contrast"],
                "current_recipe": current,
            },
        )
        assert pred_resp.status_code == 200
        pred = pred_resp.json()
        assert pred["asset_id"] == target_id
        assert pred["recipe"]["exposure_ev"] == -0.4
        assert pred["recipe"]["contrast"] == 30
        assert pred["recipe"]["highlights"] < 0
        assert pred["explanation"]
        assert len(pred["reference_asset_ids"]) >= 1

    db.close()


def test_people_pets_filter_and_entity_type_naming(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    lib_id = _insert_library(db, tmp_path / "photos")
    a_person = _insert_asset(db, lib_id, rel_path="alice.jpg", has_faces=1)
    a_pet = _insert_asset(db, lib_id, rel_path="biscuit.jpg", has_faces=1)

    with db.write_tx() as conn:
        person = faces_q.create_person(conn, "Alice", entity_type="person")
        p_face_id = faces_q.upsert_face_detection(
            conn,
            asset_id=a_person,
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_w=0.25,
            bbox_h=0.25,
            landmarks_5pt=[[0.15, 0.15], [0.25, 0.15], [0.2, 0.2], [0.16, 0.25], [0.24, 0.25]],
            det_score=0.98,
            quality_score=0.9,
            embedding_f32=_unit_vec(1),
            entity_type="person",
        )
        faces_q.assign_face(conn, p_face_id, person_id=person.id, entity_type="person")

        pet_face_id = faces_q.upsert_face_detection(
            conn,
            asset_id=a_pet,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.3,
            bbox_h=0.3,
            landmarks_5pt=[],
            det_score=0.95,
            quality_score=0.85,
            embedding_f32=_unit_vec(2),
            entity_type="pet",
        )
        # Create an unnamed pet cluster too
        pet_face_id_2 = faces_q.upsert_face_detection(
            conn,
            asset_id=a_pet,
            bbox_x=0.6,
            bbox_y=0.2,
            bbox_w=0.3,
            bbox_h=0.3,
            landmarks_5pt=[],
            det_score=0.92,
            quality_score=0.84,
            embedding_f32=_unit_vec(3),
            entity_type="pet",
        )
        cluster_row = conn.execute(
            """
            INSERT INTO face_clusters (algorithm, status, face_count, representative_face_id, entity_type)
            VALUES ('chinese_whispers', 'unreviewed', 1, ?, 'pet')
            RETURNING id
            """,
            (pet_face_id_2,),
        ).fetchone()
        pet_cluster_id = int(cluster_row["id"])
        conn.execute(
            "UPDATE face_detections SET cluster_id = ?, assignment_state = 'unassigned' WHERE id = ?",
            (pet_cluster_id, pet_face_id_2),
        )

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        # Assign pet face via API with entity_type='pet'
        assign_resp = client.post(
            f"/api/faces/{pet_face_id}/assign",
            headers={CSRF_HEADER: csrf},
            json={"new_person_name": "Biscuit", "entity_type": "pet"},
        )
        assert assign_resp.status_code == 200
        assert assign_resp.json()["face"]["entity_type"] == "pet"

        # Name pet cluster via API with entity_type='pet'
        cluster_resp = client.post(
            f"/api/people/clusters/{pet_cluster_id}/name",
            headers={CSRF_HEADER: csrf},
            json={"name": "Mochi", "entity_type": "pet"},
        )
        assert cluster_resp.status_code == 200
        assert cluster_resp.json()["person"]["entity_type"] == "pet"
        assert cluster_resp.json()["person"]["name"] == "Mochi"

        # Filter: pets only
        pets_resp = client.get("/api/people", params={"entity_type": "pet"})
        assert pets_resp.status_code == 200
        pet_names = {p["name"] for p in pets_resp.json()["people"]}
        assert pet_names == {"Biscuit", "Mochi"}
        assert all(p["entity_type"] == "pet" for p in pets_resp.json()["people"])

        # Filter: people only
        humans_resp = client.get("/api/people", params={"entity_type": "person"})
        assert humans_resp.status_code == 200
        human_names = {p["name"] for p in humans_resp.json()["people"]}
        assert human_names == {"Alice"}

        # Filter: all
        all_resp = client.get("/api/people", params={"entity_type": "all"})
        assert all_resp.status_code == 200
        all_names = {p["name"] for p in all_resp.json()["people"]}
        assert all_names == {"Alice", "Biscuit", "Mochi"}

    db.close()


def test_libraries_inbox_and_settings_sprint2c_roundtrip(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    inbox_dir = tmp_path / "syncthing_inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        # Create library with is_inbox & settle_seconds
        create_resp = client.post(
            "/api/libraries",
            headers={CSRF_HEADER: csrf},
            json={
                "name": "Phone Inbox",
                "root_path": str(inbox_dir),
                "is_inbox": True,
                "settle_seconds": 12,
            },
        )
        assert create_resp.status_code == 201
        lib = create_resp.json()
        assert lib["is_inbox"] is True
        assert lib["settle_seconds"] == 12

        # PATCH library toggling is_inbox & settle_seconds
        patch_resp = client.patch(
            f"/api/libraries/{lib['id']}",
            headers={CSRF_HEADER: csrf},
            json={"is_inbox": False, "settle_seconds": 3},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_inbox"] is False
        assert patch_resp.json()["settle_seconds"] == 3

        patch_back = client.patch(
            f"/api/libraries/{lib['id']}",
            headers={CSRF_HEADER: csrf},
            json={"is_inbox": True, "settle_seconds": 8},
        )
        assert patch_back.status_code == 200
        assert patch_back.json()["is_inbox"] is True
        assert patch_back.json()["settle_seconds"] == 8

        # Settings Sprint 2C keys round-trip
        get_s = client.get("/api/settings")
        assert get_s.status_code == 200
        s_map = get_s.json()["settings"]
        assert s_map["pet_reid_enabled"] == "true"
        assert s_map["likeness_refs_default"] == "true"
        assert s_map["xmp_ai_provenance"] == "true"

        patch_s = client.patch(
            "/api/settings",
            headers={CSRF_HEADER: csrf},
            json={
                "updates": {
                    "pet_reid_enabled": "false",
                    "likeness_refs_default": "false",
                    "xmp_ai_provenance": "false",
                }
            },
        )
        assert patch_s.status_code == 200
        updated = patch_s.json()["settings"]
        assert updated["pet_reid_enabled"] == "false"
        assert updated["likeness_refs_default"] == "false"
        assert updated["xmp_ai_provenance"] == "false"

        get_s2 = client.get("/api/settings").json()["settings"]
        assert get_s2["pet_reid_enabled"] == "false"
        assert get_s2["likeness_refs_default"] == "false"
        assert get_s2["xmp_ai_provenance"] == "false"

    db.close()


def test_cloud_approve_propagates_likeness_refs_to_queued_job(tmp_path: Path) -> None:
    app, cfg, db = _make_app(tmp_path)
    lib_id = _insert_library(db, tmp_path / "photos")
    a_target = _insert_asset(db, lib_id, rel_path="portrait.jpg", has_faces=1)

    set_secret(GEMINI_API_KEY_NAME, "AIza-test-s2c-api-key", data_dir=cfg.data_dir, use_keyring=False)
    with db.write_tx() as conn:
        conn.execute("UPDATE app_settings SET value_json = 'false' WHERE key = 'offline_mode'")
        person = faces_q.create_person(conn, "Jordan", entity_type="person")
        fid = faces_q.upsert_face_detection(
            conn,
            asset_id=a_target,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.3,
            bbox_h=0.3,
            landmarks_5pt=[[0.25, 0.25], [0.4, 0.25], [0.32, 0.32], [0.27, 0.4], [0.38, 0.4]],
            det_score=0.99,
            quality_score=0.92,
            embedding_f32=_unit_vec(9),
            entity_type="person",
        )
        faces_q.assign_face(conn, fid, person_id=person.id, entity_type="person")

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]
        approve = client.post(
            "/api/cloud/approve",
            headers={CSRF_HEADER: csrf},
            json={
                "operation_type": "cloud_cleanup_nano",
                "asset_ids": [a_target],
                "instruction": "Clean dust softly",
                "attach_likeness_refs": True,
                "reference_face_ids": [fid],
                "user_confirmed": True,
                "sync_execute": False,
            },
        )
        assert approve.status_code == 200
        job_id = approve.json()["job_id"]

    with db.read_conn() as conn:
        row = conn.execute("SELECT payload_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        payload = json.loads(str(row["payload_json"]))
        assert payload["attach_likeness_refs"] is True
        assert payload["reference_face_ids"] == [fid]

    # Mark the first queued job complete so the duplicate-request 409 guard permits the sync test
    with db.write_tx() as conn:
        conn.execute("UPDATE jobs SET status = 'succeeded' WHERE id = ?", (job_id,))

    # Also verify sync_execute=True propagates attach_likeness_refs & reference_face_ids to execute_cloud_job
    captured_sync: dict[str, Any] = {}

    def _fake_execute_cloud_job(
        _db: Any,
        _config: Any,
        *,
        job_id: int,
        job_type: str,
        approval_id: int,
        payload: dict[str, Any],
        transport: Any = None,
        use_keyring: bool = True,
    ) -> dict[str, Any]:
        captured_sync["payload"] = dict(payload)
        return {"variant_id": 77, "variant_url": "/media/variant/77"}

    import mirrormere.worker.handlers.cloud_gemini as cloud_gemini_mod

    orig_exec = cloud_gemini_mod.execute_cloud_job
    cloud_gemini_mod.execute_cloud_job = _fake_execute_cloud_job  # type: ignore[assignment]
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            sync_resp = client.post(
                "/api/cloud/approve",
                headers={CSRF_HEADER: csrf},
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [a_target],
                    "instruction": "Clean dust softly",
                    "attach_likeness_refs": True,
                    "reference_face_ids": [fid],
                    "user_confirmed": True,
                    "sync_execute": True,
                },
            )
            assert sync_resp.status_code == 200, sync_resp.text
            assert sync_resp.json()["status"] == "consumed"
            assert captured_sync["payload"]["attach_likeness_refs"] is True
            assert captured_sync["payload"]["reference_face_ids"] == [fid]
    finally:
        cloud_gemini_mod.execute_cloud_job = orig_exec

    db.close()


def test_tailscale_bearer_auth_middleware(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text("<!doctype html><html><body>Mirrormere PWA</body></html>", encoding="utf-8")
    (static_dir / "manifest.webmanifest").write_text(
        json.dumps({"name": "Mirrormere", "display": "standalone"}),
        encoding="utf-8",
    )

    secret_token = "tailscale-companion-token-0123456789abcdef"
    app, _cfg, db = _make_app(tmp_path, bearer_token=secret_token, static_dir=static_dir)

    with TestClient(app) as client:
        # SPA shell and manifest MUST load without bearer token
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "Mirrormere PWA" in root_resp.text

        manifest_resp = client.get("/manifest.webmanifest")
        assert manifest_resp.status_code == 200
        assert "application/manifest+json" in manifest_resp.headers.get("content-type", "")

        # /api/* and /media/* MUST return 401 when token is missing or invalid
        assert client.get("/api/bootstrap").status_code == 401
        unauth_briefing = client.get("/api/briefing")
        assert unauth_briefing.status_code == 401
        assert "bearer" in unauth_briefing.headers.get("www-authenticate", "").lower()

        wrong_tok = client.get("/api/briefing", headers={"Authorization": "Bearer wrong-token"})
        assert wrong_tok.status_code == 401

        assert client.get("/media/asset/1/micro").status_code == 401

        # Valid Bearer token succeeds on /api/* and passes auth on /media/*
        auth_headers = {"Authorization": f"Bearer {secret_token}"}
        ok_boot = client.get("/api/bootstrap", headers=auth_headers)
        assert ok_boot.status_code == 200
        ok_briefing = client.get("/api/briefing", headers=auth_headers)
        assert ok_briefing.status_code == 200
        # Asset 1 doesn't exist -> 404 (meaning auth passed!)
        ok_media = client.get("/media/asset/1/micro", headers=auth_headers)
        assert ok_media.status_code == 404

    db.close()


def test_cli_token_and_serve_bind_tailscale(tmp_path: Path, monkeypatch: Any) -> None:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    config_dir = tmp_path / "config"
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(config_dir))

    runner = CliRunner()

    # 1. `mirrormere token --json` creates and persists a token
    res1 = runner.invoke(cli.app, ["token", "--json"])
    assert res1.exit_code == 0, res1.output
    tok1 = json.loads(res1.output)
    assert len(tok1["token"]) >= 32
    assert tok1["rotated"] is False
    assert tok1["header"] == f"Authorization: Bearer {tok1['token']}"

    # Subsequent call returns the same token
    res2 = runner.invoke(cli.app, ["token", "--json"])
    assert res2.exit_code == 0, res2.output
    assert json.loads(res2.output)["token"] == tok1["token"]

    # `--rotate` generates a new token
    res3 = runner.invoke(cli.app, ["token", "--rotate", "--json"])
    assert res3.exit_code == 0, res3.output
    tok3 = json.loads(res3.output)
    assert tok3["rotated"] is True
    assert tok3["token"] != tok1["token"]

    # 2. `mirrormere serve --bind-tailscale` fails gracefully when tailscale is offline
    def _fake_ts_fail(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args[0], returncode=1, stdout="", stderr="Tailscale is stopped")

    monkeypatch.setattr(cli.subprocess, "run", _fake_ts_fail)
    fail_res = runner.invoke(cli.app, ["serve", "--bind-tailscale"])
    assert fail_res.exit_code != 0
    assert "tailscale" in fail_res.output.lower()

    # 3. `mirrormere serve --bind-tailscale` succeeds with detected IPv4 and auto-loaded bearer token
    captured: dict[str, Any] = {}

    def _fake_ts_ok(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args[0], returncode=0, stdout="100.64.22.9\n", stderr="")

    def _fake_create_app(**kwargs: Any) -> Any:
        captured["create_app_kwargs"] = kwargs
        return object()

    def _fake_uvicorn_run(app_obj: Any, *, host: str, port: int, log_level: str = "info") -> None:
        captured["uvicorn"] = {"host": host, "port": port, "log_level": log_level}

    monkeypatch.setattr(cli.subprocess, "run", _fake_ts_ok)
    monkeypatch.setattr(cli, "create_app", _fake_create_app)
    monkeypatch.setattr(cli.uvicorn, "run", _fake_uvicorn_run)

    ok_serve = runner.invoke(cli.app, ["serve", "--bind-tailscale", "--port", "8799"])
    assert ok_serve.exit_code == 0, ok_serve.output
    assert captured["uvicorn"]["host"] == "100.64.22.9"
    assert captured["uvicorn"]["port"] == 8799
    assert "100.64.22.9" in captured["create_app_kwargs"]["extra_allowed_hosts"]
    expected_tok = ensure_or_rotate_bearer_token(rotate=False, data_dir=data_dir, use_keyring=False)
    assert captured["create_app_kwargs"]["bearer_token"] == expected_tok


def test_pet_detect_endpoint(tmp_path: Path) -> None:
    from mirrormere.worker.handlers.pets import DetectedPet

    class _FakePetEngine:
        model_id = "test/fake-pet-engine"

        def detect_pets(self, rgb_image: np.ndarray) -> list[DetectedPet]:
            vec = np.zeros(512, dtype=np.float32)
            vec[0] = 1.0
            return [
                DetectedPet(
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.45,
                    bbox_h=0.45,
                    det_score=0.94,
                    species="dog",
                    embedding_f32=vec,
                )
            ]

    app, _cfg, db = _make_app(tmp_path, pet_engine=_FakePetEngine())
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    _write_test_jpeg(lib_root / "doggo.jpg", size=(640, 480))
    asset_id = _insert_asset(db, lib_id, rel_path="doggo.jpg", width=640, height=480)

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        missing_resp = client.post(
            "/api/assets/999999/pets/detect",
            headers={CSRF_HEADER: csrf},
        )
        assert missing_resp.status_code == 404

        resp = client.post(
            f"/api/assets/{asset_id}/pets/detect",
            headers={CSRF_HEADER: csrf},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["detected_count"] == 1
        assert len(body["faces"]) == 1
        assert body["faces"][0]["entity_type"] == "pet"
        assert body["faces"][0]["asset_id"] == asset_id

    db.close()


def test_static_gallery_export_endpoint_unencrypted_and_encrypted(tmp_path: Path) -> None:
    app, _cfg, db = _make_app(tmp_path)
    lib_root = tmp_path / "photos"
    lib_id = _insert_library(db, lib_root)
    _write_test_jpeg(lib_root / "sunset.jpg", size=(800, 600), color=(210, 120, 60))
    _write_test_jpeg(lib_root / "ocean.jpg", size=(800, 600), color=(40, 110, 190))

    secret_caption = "ULTRA_PRIVATE_FAMILY_CAPTION_99421"
    a1 = _insert_asset(
        db, lib_id, rel_path="sunset.jpg", width=800, height=600, user_caption=secret_caption
    )
    a2 = _insert_asset(
        db, lib_id, rel_path="ocean.jpg", width=800, height=600, user_caption="Pacific Coast"
    )

    with db.write_tx() as conn:
        col = cols_q.create_collection(conn, CollectionCreate(name="Summer Trip", kind="manual"))
        cols_q.add_collection_items(conn, col.id, [a1, a2])

    out_plain = tmp_path / "gallery_plain"
    out_enc = tmp_path / "gallery_encrypted"

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]

        # Missing collection -> 404
        missing = client.post(
            "/api/collections/999999/export-gallery",
            headers={CSRF_HEADER: csrf},
            json={},
        )
        assert missing.status_code == 404

        # Unencrypted export
        plain_resp = client.post(
            f"/api/collections/{col.id}/export-gallery",
            headers={CSRF_HEADER: csrf},
            json={
                "title": "Summer Trip",
                "output_dir": str(out_plain),
                "max_long_edge": 1280,
                "include_captions": True,
                "include_dates": True,
            },
        )
        assert plain_resp.status_code == 200, plain_resp.text
        plain_data = plain_resp.json()
        assert plain_data["collection_id"] == col.id
        assert plain_data["asset_count"] == 2
        assert plain_data["encrypted"] is False
        assert plain_data["total_bytes"] > 0
        plain_index = Path(plain_data["index_html_path"])
        assert plain_index.is_file()
        assert secret_caption in plain_index.read_text(encoding="utf-8")

        # Password-encrypted AES-256-GCM export
        enc_resp = client.post(
            f"/api/collections/{col.id}/export-gallery",
            headers={CSRF_HEADER: csrf},
            json={
                "title": "Private Family Album",
                "output_dir": str(out_enc),
                "password": "correct-horse-battery-staple",
                "max_long_edge": 1280,
                "include_captions": True,
            },
        )
        assert enc_resp.status_code == 200, enc_resp.text
        enc_data = enc_resp.json()
        assert enc_data["collection_id"] == col.id
        assert enc_data["asset_count"] == 2
        assert enc_data["encrypted"] is True
        enc_index = Path(enc_data["index_html_path"])
        assert enc_index.is_file()
        enc_html = enc_index.read_text(encoding="utf-8")
        assert "subtle" in enc_html
        # Zero plaintext caption leakage anywhere in encrypted output directory
        for item in out_enc.rglob("*"):
            if item.is_file():
                assert secret_caption.encode("utf-8") not in item.read_bytes()

    db.close()


def test_cli_export_gallery_json(tmp_path: Path, monkeypatch: Any) -> None:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    config_dir = tmp_path / "config"
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cache_dir))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(config_dir))

    cfg = BootstrapConfig(data_dir=data_dir, cache_dir=cache_dir, config_dir=config_dir)
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    lib_root = tmp_path / "cli_photos"
    lib_id = _insert_library(db, lib_root)
    _write_test_jpeg(lib_root / "ridge.jpg", size=(640, 480), color=(70, 120, 90))
    aid = _insert_asset(db, lib_id, rel_path="ridge.jpg", width=640, height=480, user_caption="Alpine ridge")
    with db.write_tx() as conn:
        col = cols_q.create_collection(conn, CollectionCreate(name="CLI Gallery", kind="manual"))
        cols_q.add_collection_items(conn, col.id, [aid])
    db.close()

    runner = CliRunner()
    out_dir = tmp_path / "cli_gallery_out"
    res = runner.invoke(
        cli.app,
        [
            "export-gallery",
            str(col.id),
            "--output",
            str(out_dir),
            "--max-edge",
            "1280",
            "--password",
            "cli-pass-99",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    parsed = json.loads(res.output)
    assert parsed["collection_id"] == col.id
    assert parsed["asset_count"] == 1
    assert parsed["encrypted"] is True
    assert Path(parsed["index_html_path"]).is_file()
    assert "Alpine ridge" not in Path(parsed["index_html_path"]).read_text(encoding="utf-8")
