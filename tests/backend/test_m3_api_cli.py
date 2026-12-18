"""Comprehensive Milestone 3 tests for People/Faces REST API, /media/face/{id}, multi-person search & CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import faces as faces_q


def _unit_face_vec(axis: int, perturb: float = 0.0) -> bytes:
    arr = np.zeros(512, dtype=np.float32)
    arr[axis] = 1.0
    if perturb != 0.0:
        arr[(axis + 1) % 512] = perturb
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr /= np.float32(norm)
    return arr.tobytes()


def _make_m3_app(tmp_path: Path) -> tuple[Any, BootstrapConfig, Database]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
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
    )
    return app, cfg, db


def _seed_library_and_assets(db: Database, root_path: Path, count: int = 4) -> tuple[int, list[int]]:
    root_path.mkdir(parents=True, exist_ok=True)
    asset_ids: list[int] = []
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Family", str(root_path.resolve())),
            ).fetchone()["id"]
        )
        for idx in range(count):
            rel = f"2024/photo_{idx + 1}.jpg"
            aid = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        width, height, aspect_ratio,
                        captured_at_utc, captured_year, captured_month, captured_day
                    )
                    VALUES (?, ?, '2024', ?, ?, 'jpg', 'photo', 'image/jpeg', 4096,
                            1700000000000000000, 4000, 3000, 1.3333,
                            ?, 2024, 6, ?)
                    RETURNING id
                    """,
                    (
                        lib_id,
                        rel,
                        f"photo_{idx + 1}.jpg",
                        f"photo_{idx + 1}",
                        f"2024-06-{10 + idx:02d}T12:00:00Z",
                        10 + idx,
                    ),
                ).fetchone()["id"]
            )
            assets_q.sync_asset_search_doc(conn, aid)
            asset_ids.append(aid)
    return lib_id, asset_ids


def _insert_face(
    db: Database,
    asset_id: int,
    *,
    axis: int,
    perturb: float = 0.0,
    bbox_x: float = 0.2,
    crop_rel_path: str | None = None,
) -> int:
    with db.write_tx() as conn:
        return faces_q.upsert_face_detection(
            conn,
            asset_id=asset_id,
            bbox_x=bbox_x,
            bbox_y=0.2,
            bbox_w=0.25,
            bbox_h=0.3,
            landmarks_5pt=[[0.25, 0.28], [0.38, 0.28], [0.31, 0.35], [0.27, 0.43], [0.36, 0.43]],
            det_score=0.95,
            quality_score=0.9,
            embedding_f32=_unit_face_vec(axis, perturb),
            cluster_eligible=True,
            face_pixel_size=180,
            face_crop_rel_path=crop_rel_path,
        )


def test_people_faces_full_hitl_lifecycle_csrf_and_undo(tmp_path: Path) -> None:
    app, _, db = _make_m3_app(tmp_path)
    _, asset_ids = _seed_library_and_assets(db, tmp_path / "photos", count=4)
    a1, a2, a3, a4 = asset_ids

    # Seed faces across photos
    f_c1_1 = _insert_face(db, a1, axis=0, perturb=0.01)
    f_c1_2 = _insert_face(db, a2, axis=0, perturb=0.02)
    f_b1 = _insert_face(db, a2, axis=5, perturb=0.01, bbox_x=0.55)
    f_sugg = _insert_face(db, a3, axis=0, perturb=0.03)
    f_reject = _insert_face(db, a4, axis=0, perturb=0.04)
    f_noise = _insert_face(db, a4, axis=12, bbox_x=0.6)

    # Seed two unnamed clusters
    with db.write_tx() as conn:
        c1 = int(
            conn.execute(
                """
                INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                VALUES ('chinese_whispers', ?, 2, 'unreviewed')
                RETURNING id
                """,
                (f_c1_1,),
            ).fetchone()["id"]
        )
        conn.execute(
            "UPDATE face_detections SET cluster_id = ? WHERE id IN (?, ?)",
            (c1, f_c1_1, f_c1_2),
        )

        c_ign = int(
            conn.execute(
                """
                INSERT INTO face_clusters (algorithm, representative_face_id, face_count, status)
                VALUES ('chinese_whispers', ?, 1, 'unreviewed')
                RETURNING id
                """,
                (f_noise,),
            ).fetchone()["id"]
        )
        conn.execute("UPDATE face_detections SET cluster_id = ? WHERE id = ?", (c_ign, f_noise))

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. CSRF enforcement on mutating People & Faces routes
            assert client.post(f"/api/people/clusters/{c1}/name", json={"name": "Alice"}).status_code == 403
            assert client.post(f"/api/people/clusters/{c_ign}/ignore").status_code == 403
            assert client.post("/api/people/undo", json={}).status_code == 403
            assert client.post("/api/people/recluster").status_code == 403
            assert client.post(f"/api/faces/{f_b1}/assign", json={"new_person_name": "Bob"}).status_code == 403
            assert client.post(f"/api/faces/{f_noise}/ignore").status_code == 403

            # 2. Overview lists unnamed clusters
            ov0 = client.get("/api/people")
            assert ov0.status_code == 200
            assert ov0.json()["stats"]["unnamed_clusters"] == 2
            assert ov0.json()["stats"]["named_people"] == 0

            # 3. Name cluster c1 -> "Alice" (updates FTS & enqueues text_embed)
            named = client.post(
                f"/api/people/clusters/{c1}/name",
                json={"name": "Alice"},
                headers=headers,
            )
            assert named.status_code == 200
            alice_id = named.json()["person"]["id"]
            assert named.json()["person"]["name"] == "Alice"
            assert named.json()["person"]["face_count"] == 2
            assert named.json()["batch_uuid"]

            with db.read_conn() as conn:
                embed_jobs = conn.execute(
                    "SELECT asset_id FROM jobs WHERE job_type = 'text_embed'"
                ).fetchall()
            assert {int(r["asset_id"]) for r in embed_jobs} >= {a1, a2}

            # Assign f_b1 -> new person "Bob"
            bob_res = client.post(
                f"/api/faces/{f_b1}/assign",
                json={"new_person_name": "Bob"},
                headers=headers,
            )
            assert bob_res.status_code == 200
            bob_id = bob_res.json()["face"]["person_id"]
            assert bob_res.json()["face"]["person_name"] == "Bob"

            # Mark f_sugg and f_reject as suggestions for Alice to test confirm & reject
            with db.write_tx() as conn:
                conn.execute(
                    """
                    UPDATE face_detections
                    SET assignment_state = 'auto_suggested',
                        suggested_person_id = ?,
                        suggestion_confidence = 0.78
                    WHERE id IN (?, ?)
                    """,
                    (alice_id, f_sugg, f_reject),
                )

            # 4. Person detail + Confirm suggestion + Reject ("Not This Person")
            alice_det = client.get(f"/api/people/{alice_id}")
            assert alice_det.status_code == 200
            assert len(alice_det.json()["suggestions"]) == 2

            conf = client.post(f"/api/faces/{f_sugg}/confirm", headers=headers)
            assert conf.status_code == 200
            assert conf.json()["face"]["assignment_state"] == "user_confirmed"
            assert conf.json()["face"]["person_id"] == alice_id

            rej = client.post(
                f"/api/faces/{f_reject}/reject",
                json={"person_id": alice_id},
                headers=headers,
            )
            assert rej.status_code == 200
            assert rej.json()["face"]["person_id"] is None
            assert rej.json()["face"]["suggested_person_id"] is None
            with db.read_conn() as conn:
                neg = conn.execute(
                    "SELECT 1 FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
                    (f_reject, alice_id),
                ).fetchone()
            assert neg is not None

            # 5. Rename person via PATCH /api/people/{id}
            assert client.patch(f"/api/people/{alice_id}", json={"name": "Alice M."}).status_code == 403
            renamed = client.patch(
                f"/api/people/{alice_id}",
                json={"name": "Alice M.", "is_favorite": True},
                headers=headers,
            )
            assert renamed.status_code == 200
            assert renamed.json()["name"] == "Alice M."
            assert renamed.json()["is_favorite"] is True

            # 6. Merge Bob into Alice -> then Undo via POST /api/people/undo (exact restoration!)
            merged = client.post(
                "/api/people/merge",
                json={"source_person_ids": [bob_id], "target_person_id": alice_id},
                headers=headers,
            )
            assert merged.status_code == 200
            merge_batch = merged.json()["batch_uuid"]
            assert merged.json()["target_person"]["face_count"] == 4
            assert bob_id not in {p["id"] for p in client.get("/api/people").json()["people"]}

            undone = client.post(
                "/api/people/undo",
                json={"batch_uuid": merge_batch},
                headers=headers,
            )
            assert undone.status_code == 200
            assert undone.json()["undone_batch_uuid"] == merge_batch
            assert undone.json()["action_type"] == "merge_people"
            # Bob is restored with his original face!
            bob_restored = client.get(f"/api/people/{bob_id}")
            assert bob_restored.status_code == 200
            assert bob_restored.json()["name"] == "Bob"
            assert bob_restored.json()["face_count"] == 1

            # 7. Split one face out of Alice into "Charlie" + pin exemplar on Alice
            split_res = client.post(
                f"/api/people/{alice_id}/split",
                json={
                    "face_ids": [f_sugg],
                    "new_person_name": "Charlie",
                    "add_negative_constraint": True,
                },
                headers=headers,
            )
            assert split_res.status_code == 200
            assert split_res.json()["new_person"]["name"] == "Charlie"

            pinned = client.post(
                f"/api/people/{alice_id}/prototypes/pin",
                json={"face_id": f_c1_2, "set_as_cover": True},
                headers=headers,
            )
            assert pinned.status_code == 200
            assert pinned.json()["cover_face_id"] == f_c1_2

            # 8. Confirm-all suggestions (0 remaining returns cleanly)
            conf_all = client.post(
                f"/api/people/{alice_id}/suggestions/confirm-all",
                headers=headers,
            )
            assert conf_all.status_code == 200
            assert conf_all.json()["confirmed_count"] == 0

            # 9. Asset faces endpoint & Person assets endpoint
            asset_faces = client.get(f"/api/assets/{a2}/faces")
            assert asset_faces.status_code == 200
            assert len(asset_faces.json()["faces"]) == 2

            alice_assets = client.get(f"/api/people/{alice_id}/assets")
            assert alice_assets.status_code == 200
            assert alice_assets.json()["total_count"] == 2

            # 10. Ignore cluster & ignore individual face + recluster enqueue
            ign_c = client.post(f"/api/people/clusters/{c_ign}/ignore", headers=headers)
            assert ign_c.status_code == 200 and ign_c.json()["batch_uuid"]

            ign_f = client.post(f"/api/faces/{f_reject}/ignore", headers=headers)
            assert ign_f.status_code == 200
            assert ign_f.json()["face"]["assignment_state"] == "ignored_non_face"

            recl = client.post("/api/people/recluster", headers=headers)
            assert recl.status_code == 200
            assert recl.json()["status"] == "queued"

            # 11. Settings Faces keys round-trip cleanly
            s_patch = client.patch(
                "/api/settings",
                json={
                    "updates": {
                        "face_cpu_threads": "6",
                        "face_auto_assign_threshold": "0.65",
                        "face_suggest_threshold": "0.55",
                        "face_min_margin": "0.08",
                        "face_det_min_score": "0.70",
                    }
                },
                headers=headers,
            )
            assert s_patch.status_code == 200
            s_get = client.get("/api/settings").json()["settings"]
            assert s_get["face_cpu_threads"] == "6"
            assert s_get["face_auto_assign_threshold"] == "0.65"
            assert s_get["face_suggest_threshold"] == "0.55"
            assert s_get["face_min_margin"] == "0.08"
            assert s_get["face_det_min_score"] == "0.70"
    finally:
        db.close()


def test_media_face_crop_and_multi_person_search_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(tmp_path / "config"))

    app, cfg, db = _make_m3_app(tmp_path)
    _, asset_ids = _seed_library_and_assets(db, tmp_path / "photos", count=3)
    a_evie_only, a_both, a_matt_only = asset_ids

    # Write a synthetic WebP face crop in CACHE_DIR/faces/01/1.webp
    crop_rel = "faces/01/crop_evie.webp"
    crop_abs = cfg.cache_dir / crop_rel
    crop_abs.parent.mkdir(parents=True, exist_ok=True)
    webp_bytes = b"RIFF\x12\x00\x00\x00WEBPVP8 "
    crop_abs.write_bytes(webp_bytes)

    f_e1 = _insert_face(db, a_evie_only, axis=1, crop_rel_path=crop_rel)
    f_e2 = _insert_face(db, a_both, axis=1, perturb=0.01)
    f_m1 = _insert_face(db, a_both, axis=9, bbox_x=0.6)
    f_m2 = _insert_face(db, a_matt_only, axis=9, perturb=0.01)

    with db.write_tx() as conn:
        evie = faces_q.create_person(conn, "Evie")
        matt = faces_q.create_person(conn, "Matt")
        faces_q.assign_face(conn, f_e1, person_id=evie.id)
        faces_q.assign_face(conn, f_e2, person_id=evie.id)
        faces_q.assign_face(conn, f_m1, person_id=matt.id)
        faces_q.assign_face(conn, f_m2, person_id=matt.id)

    try:
        with TestClient(app) as client:
            # 1. GET /media/face/{id} serves immutable WebP
            crop_resp = client.get(f"/media/face/{f_e1}")
            assert crop_resp.status_code == 200
            assert crop_resp.headers["content-type"].startswith("image/webp")
            assert "immutable" in crop_resp.headers["cache-control"]
            assert "max-age=31536000" in crop_resp.headers["cache-control"]
            assert crop_resp.content == webp_bytes

            assert client.get("/media/face/999999").status_code == 404

            # 2. Multi-person AND filter on GET /api/assets & GET /api/search
            both_assets = client.get(f"/api/assets?person_ids={evie.id},{matt.id}")
            assert both_assets.status_code == 200
            assert both_assets.json()["total_count"] == 1
            assert both_assets.json()["items"][0]["id"] == a_both

            both_search = client.get(f"/api/search?person_ids={evie.id},{matt.id}")
            assert both_search.status_code == 200
            assert both_search.json()["total_count"] == 1
            assert both_search.json()["items"][0]["id"] == a_both

            # Invalid person_ids returns 422
            assert client.get("/api/assets?person_ids=1,abc").status_code == 422
            assert client.get("/api/search?person_ids=notanint").status_code == 422

            # Search facets includes people
            facets = client.get("/api/search/facets").json()
            facet_names = {p["name"] for p in facets["people"]}
            assert {"Evie", "Matt"} <= facet_names
    finally:
        db.close()

    # 3. CLI: `mirrormere people --json` and `mirrormere search --person-id ... --json`
    runner = CliRunner()
    people_res = runner.invoke(cli_app, ["people", "--json"])
    assert people_res.exit_code == 0, people_res.output
    pdata = json.loads(people_res.output)
    assert pdata["stats"]["named_people"] == 2
    assert {p["name"] for p in pdata["people"]} == {"Evie", "Matt"}

    search_res = runner.invoke(
        cli_app,
        [
            "search",
            "--mode",
            "keyword",
            "--person-id",
            str(evie.id),
            "--person-id",
            str(matt.id),
            "--json",
        ],
    )
    assert search_res.exit_code == 0, search_res.output
    sdata = json.loads(search_res.output)
    assert sdata["total_count"] == 1
    assert sdata["items"][0]["id"] == a_both
