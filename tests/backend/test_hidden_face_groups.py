"""Tests for Hidden (Ignored) Face Groups lifecycle, restore/unignore, direct naming, and re-clustering preservation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.models import LibraryCreate
from mirrormere.worker.handlers.faces import run_face_clustering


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


def _unit_vec(seed: int, noise: float = 0.0, base: np.ndarray | None = None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(512).astype(np.float32)
    vec /= np.float32(np.linalg.norm(vec))
    if base is not None:
        vec = (base + noise * vec).astype(np.float32)
        vec /= np.float32(np.linalg.norm(vec))
    return vec


def _insert_asset(conn: Any, library_id: int, rel_path: str) -> int:
    name = Path(rel_path).name
    stem = Path(rel_path).stem
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, '2024', ?, ?, 'jpg', 'photo', 'image/jpeg', 4096, 1,
                '2024-06-15T12:00:00Z', 2024, 6, 15)
        RETURNING id
        """,
        (library_id, rel_path, name, stem),
    )
    return int(cur.fetchone()["id"])


def _insert_face(
    conn: Any,
    asset_id: int,
    vec: np.ndarray,
    *,
    quality: float = 0.9,
    entity_type: str = "person",
) -> int:
    return faces_q.upsert_face_detection(
        conn,
        asset_id=asset_id,
        bbox_x=0.2,
        bbox_y=0.2,
        bbox_w=0.25,
        bbox_h=0.35,
        landmarks_5pt=[
            [0.28, 0.30],
            [0.38, 0.30],
            [0.33, 0.38],
            [0.29, 0.45],
            [0.37, 0.45],
        ],
        det_score=0.95,
        quality_score=quality,
        embedding_f32=vec.tobytes(),
        entity_type=entity_type,  # type: ignore[arg-type]
    )


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.get("/api/bootstrap").json()["csrf_token"]
    return {CSRF_HEADER: token}


def test_hidden_groups_ignore_list_unignore_undo_and_pagination(tmp_path: Path) -> None:
    """Ignore -> overview count + paginated hidden list with portraits -> unignore -> undo."""
    db, cfg = _make_env(tmp_path)
    try:
        base_a = _unit_vec(10)
        base_b = _unit_vec(20)
        base_pet = _unit_vec(30)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            fids_a = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"a_{i}.jpg"),
                    _unit_vec(100 + i, 0.02, base_a),
                    quality=0.95 - i * 0.02,
                )
                for i in range(4)
            ]
            fids_b = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"b_{i}.jpg"),
                    _unit_vec(200 + i, 0.02, base_b),
                    quality=0.90 - i * 0.02,
                )
                for i in range(3)
            ]
            fids_pet = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"pet_{i}.jpg"),
                    _unit_vec(300 + i, 0.02, base_pet),
                    quality=0.88 - i * 0.02,
                    entity_type="pet",
                )
                for i in range(2)
            ]

        summary = run_face_clustering(db)
        assert summary["clusters_created"] == 3

        app = create_app(config=cfg, db=db)
        published: list[tuple[str, dict[str, Any]]] = []
        orig_publish = app.state.event_hub.publish

        def _capture_publish(event: str, data: dict[str, Any]) -> None:
            published.append((event, data))
            orig_publish(event, data)

        app.state.event_hub.publish = _capture_publish  # type: ignore[method-assign]

        with TestClient(app) as client:
            headers = _csrf_headers(client)

            ov0 = client.get("/api/people").json()
            assert ov0["ignored_cluster_count"] == 0
            assert ov0["stats"]["ignored_clusters"] == 0
            assert len(ov0["clusters"]) == 3

            cid_a = next(c["id"] for c in ov0["clusters"] if c["face_count"] == 4)
            cid_b = next(c["id"] for c in ov0["clusters"] if c["face_count"] == 3)
            cid_pet = next(c["id"] for c in ov0["clusters"] if c["entity_type"] == "pet")

            # Ignore all three clusters
            for cid, fids in ((cid_a, fids_a), (cid_b, fids_b), (cid_pet, fids_pet)):
                r_ign = client.post(
                    f"/api/people/clusters/{cid}/ignore",
                    json={"sample_face_ids": fids[:2]},
                    headers=headers,
                )
                assert r_ign.status_code == 200

            # Overview reflects ignored counts per entity_type
            ov_all = client.get("/api/people").json()
            assert ov_all["ignored_cluster_count"] == 3
            assert ov_all["stats"]["ignored_clusters"] == 3
            assert ov_all["stats"]["unnamed_clusters"] == 0

            ov_person = client.get("/api/people?entity_type=person").json()
            assert ov_person["ignored_cluster_count"] == 2

            ov_pet = client.get("/api/people?entity_type=pet").json()
            assert ov_pet["ignored_cluster_count"] == 1

            # Paginated hidden list includes sample_faces with crop_url even though faces are ignored_non_face
            page1 = client.get("/api/people/clusters/ignored?limit=2&offset=0").json()
            assert page1["total_count"] == 3
            assert page1["limit"] == 2
            assert page1["offset"] == 0
            assert len(page1["clusters"]) == 2
            assert page1["clusters"][0]["id"] == cid_a
            assert page1["clusters"][0]["face_count"] == 4
            assert len(page1["clusters"][0]["sample_faces"]) == 4
            assert all(
                sf["crop_url"].startswith("/media/face/")
                and sf["assignment_state"] == "ignored_non_face"
                for sf in page1["clusters"][0]["sample_faces"]
            )

            page2 = client.get("/api/people/clusters/ignored?limit=2&offset=2").json()
            assert page2["total_count"] == 3
            assert len(page2["clusters"]) == 1
            assert page2["clusters"][0]["id"] == cid_pet
            assert page2["clusters"][0]["entity_type"] == "pet"

            # Filter hidden list by entity_type
            pet_hidden = client.get("/api/people/clusters/ignored?entity_type=pet").json()
            assert pet_hidden["total_count"] == 1
            assert [c["id"] for c in pet_hidden["clusters"]] == [cid_pet]

            # Unignore / Restore cluster A
            published.clear()
            r_unign = client.post(
                f"/api/people/clusters/{cid_a}/unignore",
                json={"sample_face_ids": fids_a[:2]},
                headers=headers,
            )
            assert r_unign.status_code == 200
            body = r_unign.json()
            assert body["cluster_id"] == cid_a
            assert body["resolved_cluster_id"] == cid_a
            assert body["restored_faces"] == 4
            assert body["cluster"]["id"] == cid_a
            assert body["cluster"]["face_count"] == 4
            assert len(body["cluster"]["sample_faces"]) == 4
            assert any(
                ev == "people_updated" and payload.get("action") == "unignore_cluster"
                for ev, payload in published
            )

            # Verify DB state + vec_face_embeddings updated
            with db.read_conn() as rconn:
                cl_row = rconn.execute(
                    "SELECT status FROM face_clusters WHERE id = ?", (cid_a,)
                ).fetchone()
                assert cl_row["status"] == "unreviewed"
                states = {
                    r["assignment_state"]
                    for r in rconn.execute(
                        "SELECT assignment_state FROM face_detections WHERE cluster_id = ?",
                        (cid_a,),
                    ).fetchall()
                }
                assert states == {"unassigned"}
                vec_states = {
                    r["assignment_state"]
                    for r in rconn.execute(
                        f"SELECT assignment_state FROM vec_face_embeddings WHERE face_id IN ({','.join('?' for _ in fids_a)})",
                        fids_a,
                    ).fetchall()
                }
                assert vec_states == {"unassigned"}

            # Calling unignore again on an already-restored cluster returns 409
            r_dup = client.post(
                f"/api/people/clusters/{cid_a}/unignore",
                headers=headers,
            )
            assert r_dup.status_code == 409

            # Calling unignore on nonexistent cluster returns 404
            r_404 = client.post("/api/people/clusters/999999/unignore", headers=headers)
            assert r_404.status_code == 404

            # Overview now shows 1 unnamed cluster and 2 ignored clusters
            ov_after = client.get("/api/people").json()
            assert ov_after["ignored_cluster_count"] == 2
            assert ov_after["stats"]["unnamed_clusters"] == 1
            assert ov_after["clusters"][0]["id"] == cid_a

            # Undo restores cluster A back to ignored!
            r_undo = client.post(
                "/api/people/undo",
                json={"batch_uuid": body["batch_uuid"]},
                headers=headers,
            )
            assert r_undo.status_code == 200
            assert r_undo.json()["action_type"] == "unignore_cluster"
            assert r_undo.json()["affected_faces"] == 4

            ov_undone = client.get("/api/people").json()
            assert ov_undone["ignored_cluster_count"] == 3
            assert ov_undone["stats"]["unnamed_clusters"] == 0
    finally:
        db.close()


def test_name_and_assign_directly_on_ignored_cluster(tmp_path: Path) -> None:
    """Naming or assigning an ignored cluster directly clears ignored_non_face and marks cluster named."""
    db, cfg = _make_env(tmp_path)
    try:
        base_a = _unit_vec(41)
        base_b = _unit_vec(42)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            fids_a = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"name_a_{i}.jpg"),
                    _unit_vec(410 + i, 0.02, base_a),
                )
                for i in range(3)
            ]
            fids_b = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"name_b_{i}.jpg"),
                    _unit_vec(420 + i, 0.02, base_b),
                )
                for i in range(2)
            ]

        assert run_face_clustering(db)["clusters_created"] == 2

        app = create_app(config=cfg, db=db)
        with TestClient(app) as client:
            headers = _csrf_headers(client)
            ov = client.get("/api/people").json()
            cid_a = next(c["id"] for c in ov["clusters"] if c["face_count"] == 3)
            cid_b = next(c["id"] for c in ov["clusters"] if c["face_count"] == 2)

            # Ignore both clusters
            assert (
                client.post(
                    f"/api/people/clusters/{cid_a}/ignore",
                    json={"sample_face_ids": fids_a[:2]},
                    headers=headers,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/people/clusters/{cid_b}/ignore",
                    json={"sample_face_ids": fids_b[:2]},
                    headers=headers,
                ).status_code
                == 200
            )

            # 1. Name ignored cluster A directly as a new person
            r_name = client.post(
                f"/api/people/clusters/{cid_a}/name",
                json={"name": "Clara", "sample_face_ids": fids_a[:2]},
                headers=headers,
            )
            assert r_name.status_code == 200
            clara = r_name.json()["person"]
            assert clara["name"] == "Clara"
            assert clara["face_count"] == 3

            # 2. Assign ignored cluster B directly to existing person Clara
            r_assign = client.post(
                f"/api/people/clusters/{cid_b}/name",
                json={"person_id": clara["id"], "sample_face_ids": fids_b[:2]},
                headers=headers,
            )
            assert r_assign.status_code == 200
            assert r_assign.json()["person"]["face_count"] == 5

            ov_final = client.get("/api/people").json()
            assert ov_final["ignored_cluster_count"] == 0
            assert len(ov_final["people"]) == 1
            assert ov_final["people"][0]["face_count"] == 5

            with db.read_conn() as rconn:
                statuses = {
                    int(r["id"]): str(r["status"])
                    for r in rconn.execute(
                        "SELECT id, status FROM face_clusters WHERE id IN (?, ?)",
                        (cid_a, cid_b),
                    ).fetchall()
                }
                assert statuses == {cid_a: "named", cid_b: "named"}
                states = {
                    str(r["assignment_state"])
                    for r in rconn.execute(
                        "SELECT assignment_state FROM face_detections WHERE cluster_id IN (?, ?)",
                        (cid_a, cid_b),
                    ).fetchall()
                }
                assert states == {"user_confirmed"}

            # Undo direct assign on ignored cluster B reverts it cleanly back to ignored!
            r_undo = client.post(
                "/api/people/undo",
                json={"batch_uuid": r_assign.json()["batch_uuid"]},
                headers=headers,
            )
            assert r_undo.status_code == 200
            ov_reverted = client.get("/api/people").json()
            assert ov_reverted["ignored_cluster_count"] == 1
            hidden = client.get("/api/people/clusters/ignored").json()
            assert [c["id"] for c in hidden["clusters"]] == [cid_b]
    finally:
        db.close()


def test_run_face_clustering_preserves_ignored_clusters(tmp_path: Path) -> None:
    """run_face_clustering() preserves status='ignored' clusters and face links in both normal and empty passes."""
    db, cfg = _make_env(tmp_path)
    try:
        base_ignored = _unit_vec(51)
        base_active = _unit_vec(52)
        base_new = _unit_vec(53)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            fids_ignored = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"ign_{i}.jpg"),
                    _unit_vec(510 + i, 0.02, base_ignored),
                )
                for i in range(4)
            ]
            fids_active = [
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"act_{i}.jpg"),
                    _unit_vec(520 + i, 0.02, base_active),
                )
                for i in range(3)
            ]

        assert run_face_clustering(db)["clusters_created"] == 2

        with db.write_tx() as wconn:
            ov0 = faces_q.list_people_overview(wconn)
            cid_ignored = next(c.id for c in ov0.clusters if c.face_count == 4)
            cid_active = next(c.id for c in ov0.clusters if c.face_count == 3)
            faces_q.ignore_cluster(wconn, cid_ignored)

        # Pass 1: Add more unassigned faces and re-cluster (normal clustering path >= min_cluster_size)
        with db.write_tx() as wconn:
            for i in range(3):
                _insert_face(
                    wconn,
                    _insert_asset(wconn, lib.id, f"new_{i}.jpg"),
                    _unit_vec(530 + i, 0.02, base_new),
                )

        res1 = run_face_clustering(db)
        assert res1["clusters_created"] == 2  # active + new; ignored untouched

        with db.read_conn() as rconn:
            row = rconn.execute(
                "SELECT id, status FROM face_clusters WHERE id = ?", (cid_ignored,)
            ).fetchone()
            assert row is not None and row["status"] == "ignored"
            linked = [
                int(r["id"])
                for r in rconn.execute(
                    "SELECT id FROM face_detections WHERE cluster_id = ? AND assignment_state = 'ignored_non_face' ORDER BY id ASC",
                    (cid_ignored,),
                ).fetchall()
            ]
            assert linked == sorted(fids_ignored)
            hidden = faces_q.list_ignored_clusters(rconn)
            assert hidden.total_count == 1
            assert hidden.clusters[0].id == cid_ignored
            assert len(hidden.clusters[0].sample_faces) == 4

        # Pass 2: Name all remaining unreviewed clusters so unassigned count < min_cluster_size, then re-cluster
        with db.write_tx() as wconn:
            ov1 = faces_q.list_people_overview(wconn)
            for idx, cl in enumerate(ov1.clusters):
                faces_q.name_cluster(wconn, cl.id, name=f"Person {idx + 1}")

        res2 = run_face_clustering(db)
        assert res2["clusters_created"] == 0

        # Even on the < min_cluster_size fast-exit path, ignored cluster & its faces stay intact!
        with db.read_conn() as rconn:
            row2 = rconn.execute(
                "SELECT id, status FROM face_clusters WHERE id = ?", (cid_ignored,)
            ).fetchone()
            assert row2 is not None and row2["status"] == "ignored"
            linked2 = [
                int(r["id"])
                for r in rconn.execute(
                    "SELECT id FROM face_detections WHERE cluster_id = ? AND assignment_state = 'ignored_non_face' ORDER BY id ASC",
                    (cid_ignored,),
                ).fetchall()
            ]
            assert linked2 == sorted(fids_ignored)
            # And active cluster was named, not ignored
            assert rconn.execute(
                "SELECT status FROM face_clusters WHERE id = ?", (cid_active,)
            ).fetchone()["status"] == "named"
            assert len(fids_active) == 3
    finally:
        db.close()
