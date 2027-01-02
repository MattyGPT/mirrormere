"""Tests for single-transaction batch confirm/reject on person face suggestions & undo."""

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


def _insert_face(conn: Any, asset_id: int, vec: np.ndarray, *, bbox_x: float = 0.2) -> int:
    return faces_q.upsert_face_detection(
        conn,
        asset_id=asset_id,
        bbox_x=bbox_x,
        bbox_y=0.18,
        bbox_w=0.22,
        bbox_h=0.31,
        landmarks_5pt=[
            [0.25, 0.25],
            [0.35, 0.25],
            [0.30, 0.32],
            [0.26, 0.40],
            [0.34, 0.40],
        ],
        det_score=0.96,
        quality_score=0.9,
        embedding_f32=vec.tobytes(),
    )


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.get("/api/bootstrap").json()["csrf_token"]
    return {CSRF_HEADER: token}


def test_batch_confirm_selected_reject_selected_reject_all_and_undo(tmp_path: Path) -> None:
    """Confirm Selected -> Reject Selected -> Reject All -> Undo restores faces & negative constraints."""
    db, cfg = _make_env(tmp_path)
    try:
        base = _unit_vec(42)
        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            seed_asset = _insert_asset(wconn, lib.id, "seed.jpg")
            seed_face = _insert_face(wconn, seed_asset, base)
            assigned = faces_q.assign_face(wconn, seed_face, new_person_name="Alex")
            person_id = int(assigned["face"].person_id)

            # Create 6 pending suggestions for Alex
            sug_fids: list[int] = []
            for idx in range(6):
                aid = _insert_asset(wconn, lib.id, f"sug_{idx}.jpg")
                fid = _insert_face(
                    wconn,
                    aid,
                    _unit_vec(100 + idx, 0.05, base),
                    bbox_x=0.1 + idx * 0.05,
                )
                wconn.execute(
                    """
                    UPDATE face_detections
                    SET assignment_state = 'auto_suggested',
                        suggested_person_id = ?,
                        suggestion_confidence = ?
                    WHERE id = ?
                    """,
                    (person_id, 0.75 - idx * 0.03, fid),
                )
                faces_q._sync_vec_face_row(wconn, fid)
                sug_fids.append(fid)

        app = create_app(db=db, config=cfg)
        with TestClient(app) as client:
            headers = _csrf_headers(client)

            # 1. Verify detail suggestions include asset_id + normalized bbox coords for lightbox
            detail = client.get(f"/api/people/{person_id}").json()
            assert len(detail["suggestions"]) == 6
            first_sug = detail["suggestions"][0]
            assert first_sug["asset_id"] > 0
            assert 0.0 <= first_sug["bbox_x"] <= 1.0
            assert first_sug["bbox_w"] > 0.0
            assert first_sug["bbox_h"] > 0.0

            # 2. Safety check: explicit empty list is a strict no-op (never confirms/rejects all)
            noop_confirm = client.post(
                f"/api/people/{person_id}/suggestions/confirm",
                json={"face_ids": []},
                headers=headers,
            )
            assert noop_confirm.status_code == 200
            assert noop_confirm.json()["confirmed_count"] == 0
            assert noop_confirm.json()["batch_uuid"] is None

            noop_reject = client.post(
                f"/api/people/{person_id}/suggestions/reject",
                json={"face_ids": []},
                headers=headers,
            )
            assert noop_reject.status_code == 200
            assert noop_reject.json()["rejected_count"] == 0
            assert noop_reject.json()["batch_uuid"] is None

            # 3. Confirm Selected (first 2 suggestions) in a single transaction
            selected_confirm = sug_fids[:2]
            res_conf = client.post(
                f"/api/people/{person_id}/suggestions/confirm",
                json={"face_ids": selected_confirm},
                headers=headers,
            )
            assert res_conf.status_code == 200
            conf_body = res_conf.json()
            assert conf_body["confirmed_count"] == 2
            assert sorted(conf_body["confirmed_face_ids"]) == sorted(selected_confirm)
            assert conf_body["batch_uuid"]
            assert conf_body["person"]["face_count"] == 3  # seed + 2 confirmed
            assert conf_body["person"]["suggestion_count"] == 4

            # 4. Reject Selected (next 2 suggestions) -> records negative constraints
            selected_reject = sug_fids[2:4]
            res_rej = client.post(
                f"/api/people/{person_id}/suggestions/reject",
                json={"face_ids": selected_reject},
                headers=headers,
            )
            assert res_rej.status_code == 200
            rej_body = res_rej.json()
            assert rej_body["rejected_count"] == 2
            assert sorted(rej_body["rejected_face_ids"]) == sorted(selected_reject)
            assert rej_body["batch_uuid"]
            assert rej_body["person"]["suggestion_count"] == 2

            with db.read_conn() as rconn:
                neg_rows = rconn.execute(
                    "SELECT face_id FROM person_negative_constraints WHERE rejected_person_id = ?",
                    (person_id,),
                ).fetchall()
                assert sorted(int(r["face_id"]) for r in neg_rows) == sorted(selected_reject)

            # 5. Reject All remaining (last 2 suggestions) with omitted face_ids
            res_rej_all = client.post(
                f"/api/people/{person_id}/suggestions/reject",
                json={},
                headers=headers,
            )
            assert res_rej_all.status_code == 200
            rej_all_body = res_rej_all.json()
            assert rej_all_body["rejected_count"] == 2
            assert sorted(rej_all_body["rejected_face_ids"]) == sorted(sug_fids[4:])
            assert rej_all_body["person"]["suggestion_count"] == 0

            # Verify 0 pending suggestions remain and all 4 rejected faces have negative constraints
            after_detail = client.get(f"/api/people/{person_id}").json()
            assert after_detail["suggestions"] == []
            with db.read_conn() as rconn:
                neg_rows = rconn.execute(
                    "SELECT face_id FROM person_negative_constraints WHERE rejected_person_id = ?",
                    (person_id,),
                ).fetchall()
                assert sorted(int(r["face_id"]) for r in neg_rows) == sorted(sug_fids[2:])

            # 6. Undo Reject All -> restores last 2 suggestions & deletes their negative constraints!
            undo_all = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_all.status_code == 200
            assert undo_all.json()["action_type"] == "reject_all_suggestions"
            assert undo_all.json()["affected_faces"] == 2

            restored_detail = client.get(f"/api/people/{person_id}").json()
            assert sorted(f["id"] for f in restored_detail["suggestions"]) == sorted(sug_fids[4:])
            with db.read_conn() as rconn:
                neg_rows = rconn.execute(
                    "SELECT face_id FROM person_negative_constraints WHERE rejected_person_id = ?",
                    (person_id,),
                ).fetchall()
                assert sorted(int(r["face_id"]) for r in neg_rows) == sorted(selected_reject)

            # 7. Undo Reject Selected -> restores middle 2 suggestions & deletes their negative constraints
            undo_sel_rej = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_sel_rej.status_code == 200
            assert undo_sel_rej.json()["action_type"] == "reject_suggestions"
            assert undo_sel_rej.json()["affected_faces"] == 2

            with db.read_conn() as rconn:
                neg_count = rconn.execute(
                    "SELECT COUNT(*) FROM person_negative_constraints WHERE rejected_person_id = ?",
                    (person_id,),
                ).fetchone()[0]
                assert int(neg_count) == 0

            # 8. Undo Confirm Selected -> restores first 2 back to auto_suggested
            undo_sel_conf = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_sel_conf.status_code == 200
            assert undo_sel_conf.json()["action_type"] == "confirm_suggestions"
            assert undo_sel_conf.json()["affected_faces"] == 2

            final_detail = client.get(f"/api/people/{person_id}").json()
            assert len(final_detail["suggestions"]) == 6
            assert final_detail["face_count"] == 1
    finally:
        db.close()


def test_confirm_all_global_suggestions_entity_scoping_and_undo(tmp_path: Path) -> None:
    """Global Approve All Suggestions confirms across active people/pets, respects entity_type, and undoes atomically."""
    db, cfg = _make_env(tmp_path)
    try:
        base_alex = _unit_vec(10)
        base_evie = _unit_vec(20)
        base_milo = _unit_vec(30)
        base_hidden = _unit_vec(40)

        with db.write_tx() as wconn:
            lib = libs_q.create_library(
                wconn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )

            # Seed Alex (person), Evie (person), Milo (pet), and HiddenGuy (is_hidden=1)
            alex_seed = _insert_face(wconn, _insert_asset(wconn, lib.id, "alex_seed.jpg"), base_alex)
            alex_id = int(faces_q.assign_face(wconn, alex_seed, new_person_name="Alex")["face"].person_id)

            evie_seed = _insert_face(wconn, _insert_asset(wconn, lib.id, "evie_seed.jpg"), base_evie)
            evie_id = int(faces_q.assign_face(wconn, evie_seed, new_person_name="Evie")["face"].person_id)

            milo_seed = faces_q.upsert_face_detection(
                wconn,
                asset_id=_insert_asset(wconn, lib.id, "milo_seed.jpg"),
                bbox_x=0.2,
                bbox_y=0.2,
                bbox_w=0.25,
                bbox_h=0.25,
                landmarks_5pt=[[0.25, 0.25], [0.35, 0.25], [0.30, 0.32], [0.26, 0.40], [0.34, 0.40]],
                det_score=0.95,
                quality_score=0.9,
                embedding_f32=base_milo.tobytes(),
                entity_type="pet",
            )
            milo_id = int(
                faces_q.assign_face(
                    wconn, milo_seed, new_person_name="Milo", entity_type="pet"
                )["face"].person_id
            )

            hidden_seed = _insert_face(
                wconn, _insert_asset(wconn, lib.id, "hidden_seed.jpg"), base_hidden
            )
            hidden_id = int(
                faces_q.assign_face(wconn, hidden_seed, new_person_name="HiddenGuy")["face"].person_id
            )
            wconn.execute("UPDATE people SET is_hidden = 1 WHERE id = ?", (hidden_id,))

            def _add_suggestions(
                person_id: int,
                prefix: str,
                base_vec: np.ndarray,
                count: int,
                *,
                entity_type: str = "person",
            ) -> list[int]:
                fids: list[int] = []
                for idx in range(count):
                    aid = _insert_asset(wconn, lib.id, f"{prefix}_{idx}.jpg")
                    fid = faces_q.upsert_face_detection(
                        wconn,
                        asset_id=aid,
                        bbox_x=0.2,
                        bbox_y=0.2,
                        bbox_w=0.2,
                        bbox_h=0.25,
                        landmarks_5pt=[
                            [0.25, 0.25],
                            [0.35, 0.25],
                            [0.30, 0.32],
                            [0.26, 0.40],
                            [0.34, 0.40],
                        ],
                        det_score=0.94,
                        quality_score=0.88,
                        embedding_f32=_unit_vec(500 + person_id * 10 + idx, 0.04, base_vec).tobytes(),
                        entity_type=entity_type,
                    )
                    wconn.execute(
                        """
                        UPDATE face_detections
                        SET assignment_state = 'auto_suggested',
                            suggested_person_id = ?,
                            suggestion_confidence = ?
                        WHERE id = ?
                        """,
                        (person_id, 0.80 - idx * 0.02, fid),
                    )
                    faces_q._sync_vec_face_row(wconn, fid)
                    fids.append(fid)
                return fids

            alex_sugs = _add_suggestions(alex_id, "alex_sug", base_alex, 3)
            evie_sugs = _add_suggestions(evie_id, "evie_sug", base_evie, 2)
            milo_sugs = _add_suggestions(milo_id, "milo_sug", base_milo, 2, entity_type="pet")
            hidden_sugs = _add_suggestions(hidden_id, "hidden_sug", base_hidden, 1)

        app = create_app(db=db, config=cfg)
        with TestClient(app) as client:
            headers = _csrf_headers(client)

            # 1. Confirm only pet suggestions -> touches Milo, leaves Alex & Evie pending
            pet_resp = client.post(
                "/api/people/suggestions/confirm-all",
                json={"entity_type": "pet"},
                headers=headers,
            )
            assert pet_resp.status_code == 200
            pet_body = pet_resp.json()
            assert pet_body["confirmed_count"] == 2
            assert pet_body["affected_people_count"] == 1
            assert pet_body["affected_person_ids"] == [milo_id]
            assert pet_body["batch_uuid"]
            assert len(pet_body["updated_people"]) == 1
            assert pet_body["updated_people"][0]["id"] == milo_id
            assert pet_body["updated_people"][0]["face_count"] == 3
            assert pet_body["updated_people"][0]["suggestion_count"] == 0

            # Alex & Evie still have pending suggestions
            assert client.get(f"/api/people/{alex_id}").json()["suggestion_count"] == 3
            assert client.get(f"/api/people/{evie_id}").json()["suggestion_count"] == 2

            # Undo pet-only approval -> restores Milo's 2 suggestions
            undo_pet = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_pet.status_code == 200
            assert undo_pet.json()["action_type"] == "confirm_all_suggestions"
            assert undo_pet.json()["affected_faces"] == 2
            assert undo_pet.json()["affected_people"] == 1
            assert client.get(f"/api/people/{milo_id}").json()["suggestion_count"] == 2

            # 2. Confirm ALL suggestions across active people & pets (excludes HiddenGuy)
            all_resp = client.post(
                "/api/people/suggestions/confirm-all",
                json={},
                headers=headers,
            )
            assert all_resp.status_code == 200
            all_body = all_resp.json()
            assert all_body["confirmed_count"] == 7
            assert all_body["affected_people_count"] == 3
            assert sorted(all_body["affected_person_ids"]) == sorted([alex_id, evie_id, milo_id])
            assert all_body["batch_uuid"]
            by_id = {p["id"]: p for p in all_body["updated_people"]}
            assert by_id[alex_id]["face_count"] == 4
            assert by_id[alex_id]["suggestion_count"] == 0
            assert by_id[evie_id]["face_count"] == 3
            assert by_id[evie_id]["suggestion_count"] == 0
            assert by_id[milo_id]["face_count"] == 3
            assert by_id[milo_id]["suggestion_count"] == 0

            # Hidden person's suggestion remains untouched, and face_detections + face_embeddings intact
            with db.read_conn() as rconn:
                hidden_row = rconn.execute(
                    "SELECT assignment_state, suggested_person_id FROM face_detections WHERE id = ?",
                    (hidden_sugs[0],),
                ).fetchone()
                assert hidden_row["assignment_state"] == "auto_suggested"
                assert int(hidden_row["suggested_person_id"]) == hidden_id

                for fid, expected_pid in [
                    (alex_sugs[0], alex_id),
                    (evie_sugs[0], evie_id),
                    (milo_sugs[0], milo_id),
                ]:
                    fd_row = rconn.execute(
                        "SELECT person_id, assignment_state FROM face_detections WHERE id = ?",
                        (fid,),
                    ).fetchone()
                    assert int(fd_row["person_id"]) == expected_pid
                    assert fd_row["assignment_state"] == "user_confirmed"
                    emb_row = rconn.execute(
                        "SELECT length(embedding_f32) AS nbytes FROM face_embeddings WHERE face_id = ?",
                        (fid,),
                    ).fetchone()
                    assert emb_row is not None and int(emb_row["nbytes"]) == 512 * 4

            # 3. Calling again is a clean no-op with no audit entry
            noop_resp = client.post(
                "/api/people/suggestions/confirm-all",
                json={"entity_type": "all"},
                headers=headers,
            )
            assert noop_resp.status_code == 200
            assert noop_resp.json()["confirmed_count"] == 0
            assert noop_resp.json()["affected_people_count"] == 0
            assert noop_resp.json()["batch_uuid"] is None
            assert noop_resp.json()["updated_people"] == []

            # 4. Single Undo reverts the entire 7-face, 3-person batch bit-for-bit
            undo_all = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_all.status_code == 200
            assert undo_all.json()["action_type"] == "confirm_all_suggestions"
            assert undo_all.json()["affected_faces"] == 7
            assert undo_all.json()["affected_people"] == 3

            assert client.get(f"/api/people/{alex_id}").json()["suggestion_count"] == 3
            assert client.get(f"/api/people/{evie_id}").json()["suggestion_count"] == 2
            assert client.get(f"/api/people/{milo_id}").json()["suggestion_count"] == 2

            with db.read_conn() as rconn:
                for fid in [*alex_sugs, *evie_sugs, *milo_sugs]:
                    fd_row = rconn.execute(
                        "SELECT person_id, assignment_state FROM face_detections WHERE id = ?",
                        (fid,),
                    ).fetchone()
                    assert fd_row["person_id"] is None
                    assert fd_row["assignment_state"] == "auto_suggested"
                    emb_row = rconn.execute(
                        "SELECT length(embedding_f32) AS nbytes FROM face_embeddings WHERE face_id = ?",
                        (fid,),
                    ).fetchone()
                    assert emb_row is not None and int(emb_row["nbytes"]) == 512 * 4
    finally:
        db.close()


def test_list_all_suggestions_and_cross_person_batch_confirm_reject_undo(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    try:
        base_alex = _unit_vec(1)
        base_evie = _unit_vec(2)
        base_milo = _unit_vec(3)
        base_hidden = _unit_vec(4)

        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            lib_id = lib.id
            landmarks = [
                [0.25, 0.25],
                [0.35, 0.25],
                [0.30, 0.32],
                [0.26, 0.40],
                [0.34, 0.40],
            ]

            def _make_person(
                name: str,
                vec: np.ndarray,
                *,
                entity_type: str = "person",
                hidden: bool = False,
            ) -> int:
                aid = _insert_asset(conn, lib_id, f"{name.lower()}_seed.jpg")
                fid = faces_q.upsert_face_detection(
                    conn,
                    asset_id=aid,
                    bbox_x=0.1,
                    bbox_y=0.1,
                    bbox_w=0.2,
                    bbox_h=0.2,
                    landmarks_5pt=landmarks,
                    det_score=0.98,
                    quality_score=0.95,
                    embedding_f32=vec.tobytes(),
                    entity_type=entity_type,
                )
                res = faces_q.assign_face(conn, fid, new_person_name=name, entity_type=entity_type)
                pid = int(res["face"].person_id)
                if hidden:
                    conn.execute("UPDATE people SET is_hidden = 1 WHERE id = ?", (pid,))
                return pid

            alex_id = _make_person("Alex", base_alex)
            evie_id = _make_person("Evie", base_evie)
            milo_id = _make_person("Milo", base_milo, entity_type="pet")
            hidden_id = _make_person("HiddenGuy", base_hidden, hidden=True)

            def _add_sug(
                pid: int,
                tag: str,
                vec: np.ndarray,
                conf: float,
                *,
                entity_type: str = "person",
            ) -> int:
                aid = _insert_asset(conn, lib_id, f"{tag}.jpg")
                fid = faces_q.upsert_face_detection(
                    conn,
                    asset_id=aid,
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.2,
                    bbox_h=0.2,
                    landmarks_5pt=landmarks,
                    det_score=0.95,
                    quality_score=0.9,
                    embedding_f32=vec.tobytes(),
                    entity_type=entity_type,
                )
                conn.execute(
                    """
                    UPDATE face_detections
                    SET assignment_state = 'auto_suggested',
                        suggested_person_id = ?,
                        suggestion_confidence = ?
                    WHERE id = ?
                    """,
                    (pid, conf, fid),
                )
                return fid

            alex_f1 = _add_sug(alex_id, "alex_1", base_alex, 0.92)
            alex_f2 = _add_sug(alex_id, "alex_2", base_alex, 0.61)
            alex_f3 = _add_sug(alex_id, "alex_3", base_alex, 0.78)
            evie_f1 = _add_sug(evie_id, "evie_1", base_evie, 0.85)
            evie_f2 = _add_sug(evie_id, "evie_2", base_evie, 0.55)
            milo_f1 = _add_sug(milo_id, "milo_1", base_milo, 0.88, entity_type="pet")
            hidden_f1 = _add_sug(hidden_id, "hidden_1", base_hidden, 0.99)

        app = create_app(db=db, config=cfg)
        with TestClient(app) as client:
            headers = _csrf_headers(client)

            # 1. GET /api/people/suggestions default (confidence_desc) excludes hidden person
            res_all = client.get("/api/people/suggestions")
            assert res_all.status_code == 200
            body_all = res_all.json()
            assert body_all["total_count"] == 6
            assert body_all["global_total_count"] == 6
            ids_desc = [f["id"] for f in body_all["suggestions"]]
            assert hidden_f1 not in ids_desc
            assert ids_desc == [alex_f1, milo_f1, evie_f1, alex_f3, alex_f2, evie_f2]
            assert [p["person_id"] for p in body_all["people"]] == [alex_id, evie_id, milo_id]
            assert body_all["people"][0]["suggestion_count"] == 3

            # 2. Sort confidence_asc puts lowest confidence first
            res_asc = client.get("/api/people/suggestions?sort=confidence_asc")
            assert res_asc.status_code == 200
            assert [f["id"] for f in res_asc.json()["suggestions"]] == [
                evie_f2,
                alex_f2,
                alex_f3,
                evie_f1,
                milo_f1,
                alex_f1,
            ]

            # 3. Sort by person groups most-suggestions-first
            res_person_sort = client.get("/api/people/suggestions?sort=person")
            assert res_person_sort.status_code == 200
            assert [f["suggested_person_id"] for f in res_person_sort.json()["suggestions"]] == [
                alex_id,
                alex_id,
                alex_id,
                evie_id,
                evie_id,
                milo_id,
            ]

            # 4. Filter by person_id & paginate while keeping full people summary
            res_evie = client.get(f"/api/people/suggestions?person_id={evie_id}&limit=1&offset=0")
            assert res_evie.status_code == 200
            evie_body = res_evie.json()
            assert evie_body["total_count"] == 2
            assert evie_body["global_total_count"] == 6
            assert len(evie_body["people"]) == 3
            assert [f["id"] for f in evie_body["suggestions"]] == [evie_f1]

            # 5. Entity type filter (pet)
            res_pet = client.get("/api/people/suggestions?entity_type=pet")
            assert res_pet.status_code == 200
            assert res_pet.json()["total_count"] == 1
            assert [f["id"] for f in res_pet.json()["suggestions"]] == [milo_f1]

            # 6. Cross-person batch CONFIRM (Alex + Evie in one atomic undoable batch)
            conf_resp = client.post(
                "/api/people/suggestions/confirm",
                json={"face_ids": [alex_f1, evie_f1]},
                headers=headers,
            )
            assert conf_resp.status_code == 200
            conf_body = conf_resp.json()
            assert conf_body["confirmed_count"] == 2
            assert sorted(conf_body["confirmed_face_ids"]) == sorted([alex_f1, evie_f1])
            assert conf_body["affected_people_count"] == 2
            assert sorted(conf_body["affected_person_ids"]) == sorted([alex_id, evie_id])
            assert conf_body["batch_uuid"]
            assert client.get("/api/people/suggestions").json()["total_count"] == 4

            # 7. Cross-person batch REJECT (Alex + Evie) creates negative constraints per person
            rej_resp = client.post(
                "/api/people/suggestions/reject",
                json={"face_ids": [alex_f2, evie_f2]},
                headers=headers,
            )
            assert rej_resp.status_code == 200
            rej_body = rej_resp.json()
            assert rej_body["rejected_count"] == 2
            assert rej_body["affected_people_count"] == 2
            assert rej_body["batch_uuid"]
            assert client.get("/api/people/suggestions").json()["total_count"] == 2

            with db.read_conn() as rconn:
                negs = {
                    (int(r["face_id"]), int(r["rejected_person_id"]))
                    for r in rconn.execute(
                        "SELECT face_id, rejected_person_id FROM person_negative_constraints"
                    ).fetchall()
                }
                assert (alex_f2, alex_id) in negs
                assert (evie_f2, evie_id) in negs

            # 8. Undo cross-person REJECT restores both faces & removes negative constraints
            undo_rej = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_rej.status_code == 200
            assert undo_rej.json()["action_type"] == "reject_suggestions"
            assert undo_rej.json()["affected_faces"] == 2
            assert client.get("/api/people/suggestions").json()["total_count"] == 4
            with db.read_conn() as rconn:
                cnt = rconn.execute("SELECT COUNT(*) FROM person_negative_constraints").fetchone()[0]
                assert cnt == 0

            # 9. Undo cross-person CONFIRM restores both confirmed faces back to auto_suggested
            undo_conf = client.post("/api/people/undo", json={}, headers=headers)
            assert undo_conf.status_code == 200
            assert undo_conf.json()["action_type"] == "confirm_suggestions"
            assert undo_conf.json()["affected_faces"] == 2
            assert client.get("/api/people/suggestions").json()["total_count"] == 6
    finally:
        db.close()
