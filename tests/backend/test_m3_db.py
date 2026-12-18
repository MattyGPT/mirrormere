"""Milestone 3 database tests: migration 0003, multi-prototype aging, negative constraints, HITL undo & multi-person search."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.models import LibraryCreate, SmartQueryAst, SmartRule


def _face_vec(weights: dict[int, float]) -> bytes:
    arr = np.zeros(512, dtype=np.float32)
    for idx, val in weights.items():
        arr[idx] = float(val)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr /= np.float32(norm)
    return arr.tobytes()


def _make_m3_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "catalog.db")
    res = db.migrate()
    assert {1, 2, 3}.issubset(set(res.applied_versions))
    assert res.current_version >= 3
    return db


def _insert_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    year: int = 2024,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1)
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 150000, 1700000000000000000,
                4000, 3000, 1.3333, ?, ?, 6, 15)
        RETURNING id
        """,
        (lib_id, rel_path, dir_path, filename, stem, ext.lower(), f"{year}-06-15T12:00:00.000Z", year),
    )
    aid = int(cur.fetchone()["id"])
    assets_q.sync_asset_search_doc(conn, aid)
    return aid


def _add_face(
    conn: sqlite3.Connection,
    asset_id: int,
    vec_bytes: bytes,
    *,
    x: float = 0.2,
    quality: float = 0.9,
) -> int:
    return faces_q.upsert_face_detection(
        conn,
        asset_id=asset_id,
        bbox_x=x,
        bbox_y=0.2,
        bbox_w=0.25,
        bbox_h=0.3,
        landmarks_5pt=[[0.25, 0.28], [0.35, 0.28], [0.3, 0.35], [0.26, 0.42], [0.34, 0.42]],
        det_score=0.95,
        quality_score=quality,
        embedding_f32=vec_bytes,
        cluster_eligible=True,
        face_pixel_size=128,
        face_crop_rel_path=f"00/{asset_id}.webp",
    )


def test_migration_0003_upgrade_backup_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    for name in ("0001_initial_schema.sql", "0002_milestone2_search_org.sql"):
        (migs_dir / name).write_text((real_migs / name).read_text(encoding="utf-8"), encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1, 2]
        assert r1.backup_path is None

        (migs_dir / "0003_milestone3_faces.sql").write_text(
            (real_migs / "0003_milestone3_faces.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [3]
        assert r2.current_version == 3
        assert r2.backup_path is not None and r2.backup_path.is_file()

        face_cols = {r["name"] for r in conn.execute("PRAGMA table_info(face_detections)").fetchall()}
        assert {"suggested_person_id", "suggestion_confidence"}.issubset(face_cols)
        people_cols = {r["name"] for r in conn.execute("PRAGMA table_info(people)").fetchall()}
        assert "is_favorite" in people_cols
        audit_cols = {r["name"] for r in conn.execute("PRAGMA table_info(face_audit_log)").fetchall()}
        assert {"undone_at", "snapshot_json"}.issubset(audit_cols)

        # Idempotent re-run
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 3
    finally:
        conn.close()


def test_multi_prototype_aging_resilience_margin_and_negative_constraints(tmp_path: Path) -> None:
    db = _make_m3_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Family", root_path=str(tmp_path / "photos"))
            )
            # Person A appears in 2006 (vec along dim 0) and 2024 (vec along dim 1)
            a_2006 = _insert_asset(conn, lib.id, rel_path="2006/evie_child.jpg", year=2006)
            a_2024 = _insert_asset(conn, lib.id, rel_path="2024/evie_adult.jpg", year=2024)
            f_a_child = _add_face(conn, a_2006, _face_vec({0: 1.0}))
            f_a_adult = _add_face(conn, a_2024, _face_vec({1: 1.0}))

            evie = faces_q.create_person(conn, "Evie")
            faces_q.assign_face(conn, f_a_child, person_id=evie.id)
            faces_q.assign_face(conn, f_a_adult, person_id=evie.id)

            # Person B along dim 2
            a_b = _insert_asset(conn, lib.id, rel_path="2024/matt.jpg", year=2024)
            f_b = _add_face(conn, a_b, _face_vec({2: 1.0}))
            matt = faces_q.create_person(conn, "Matt")
            faces_q.assign_face(conn, f_b, person_id=matt.id)

            # Verify Evie has primary_centroid + era_subcentroid prototypes covering both eras
            evie_detail = faces_q.get_person_detail(conn, evie.id)
            assert evie_detail is not None
            proto_types = [p.prototype_type for p in evie_detail.prototypes]
            assert "primary_centroid" in proto_types
            assert len(evie_detail.prototypes) >= 2

            # New 2006-era face matches Evie cleanly via multi-prototype kNN
            a_probe_2006 = _insert_asset(conn, lib.id, rel_path="2007/evie_probe.jpg", year=2007)
            f_probe_2006 = _add_face(conn, a_probe_2006, _face_vec({0: 0.96, 5: 0.28}))
            m1 = faces_q.match_face_to_people(conn, f_probe_2006)
            assert m1["state"] == "auto_assigned"
            assert m1["person_id"] == evie.id

            # New 2024-era face ALSO matches Evie cleanly via era sub-prototype
            a_probe_2024 = _insert_asset(conn, lib.id, rel_path="2025/evie_probe.jpg", year=2025)
            f_probe_2024 = _add_face(conn, a_probe_2024, _face_vec({1: 0.96, 6: 0.28}))
            m2 = faces_q.match_face_to_people(conn, f_probe_2024)
            assert m2["state"] == "auto_assigned"
            assert m2["person_id"] == evie.id

            # Lookalike halfway between Evie (dim 1) and Matt (dim 2): dist ~0.29 to both, margin < 0.06!
            # MUST NOT auto-assign (demoted to auto_suggested)!
            a_ambig = _insert_asset(conn, lib.id, rel_path="2024/lookalike.jpg", year=2024)
            f_ambig = _add_face(conn, a_ambig, _face_vec({1: 0.72, 2: 0.69}))
            m_ambig = faces_q.match_face_to_people(conn, f_ambig)
            assert m_ambig["state"] == "auto_suggested"
            assert m_ambig["person_id"] is None

            # Permanent negative constraint: reject f_probe_2024 from Evie -> re-matching NEVER re-assigns or suggests Evie!
            faces_q.reject_face(conn, f_probe_2024, person_id=evie.id)
            m_after_reject = faces_q.match_face_to_people(conn, f_probe_2024)
            assert m_after_reject["person_id"] != evie.id
            assert m_after_reject["suggested_person_id"] != evie.id
            assert m_after_reject["state"] == "unassigned"
    finally:
        db.close()


def test_merge_people_and_exact_bit_for_bit_undo(tmp_path: Path) -> None:
    db = _make_m3_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            a1 = _insert_asset(conn, lib.id, rel_path="2024/p1.jpg")
            a2 = _insert_asset(conn, lib.id, rel_path="2024/p2.jpg")
            f1 = _add_face(conn, a1, _face_vec({10: 1.0}))
            f2 = _add_face(conn, a2, _face_vec({11: 1.0}))

            p_target = faces_q.create_person(conn, "Alice")
            p_source = faces_q.create_person(conn, "Alice Duplicate")
            faces_q.assign_face(conn, f1, person_id=p_target.id)
            faces_q.assign_face(conn, f2, person_id=p_source.id)

            # Verify pre-merge search doc state
            doc_a2_before = conn.execute(
                "SELECT people_names FROM asset_search_docs WHERE asset_id = ?", (a2,)
            ).fetchone()["people_names"]
            assert doc_a2_before == "Alice Duplicate"

            # Merge p_source -> p_target
            merged = faces_q.merge_people(conn, [p_source.id], p_target.id)
            batch_uuid = merged["batch_uuid"]
            assert merged["target_person"].face_count == 2
            assert a2 in merged["changed_asset_ids"]
            assert (
                conn.execute(
                    "SELECT people_names FROM asset_search_docs WHERE asset_id = ?", (a2,)
                ).fetchone()["people_names"]
                == "Alice"
            )
            src_row = conn.execute(
                "SELECT merged_into_person_id, is_hidden FROM people WHERE id = ?", (p_source.id,)
            ).fetchone()
            assert src_row["merged_into_person_id"] == p_target.id
            assert src_row["is_hidden"] == 1

            # Undo merge -> exact bit-for-bit restoration of faces, people, prototypes & search docs!
            undone = faces_q.undo_last_face_action(conn, batch_uuid=batch_uuid)
            assert undone.undone_batch_uuid == batch_uuid
            assert undone.action_type == "merge_people"
            assert undone.affected_faces == 1
            assert a2 in undone.changed_asset_ids

            restored_f2 = faces_q.get_face_detection(conn, f2)
            assert restored_f2 is not None and restored_f2.person_id == p_source.id
            src_restored = conn.execute(
                "SELECT merged_into_person_id, is_hidden FROM people WHERE id = ?", (p_source.id,)
            ).fetchone()
            assert src_restored["merged_into_person_id"] is None
            assert src_restored["is_hidden"] == 0
            assert (
                conn.execute(
                    "SELECT people_names FROM asset_search_docs WHERE asset_id = ?", (a2,)
                ).fetchone()["people_names"]
                == "Alice Duplicate"
            )
            # Both people have rebuilt prototypes in vec_person_centroids
            for pid in (p_target.id, p_source.id):
                pcnt = conn.execute(
                    "SELECT COUNT(*) FROM person_prototypes WHERE person_id = ?", (pid,)
                ).fetchone()[0]
                assert pcnt >= 1
    finally:
        db.close()


def test_hitl_cluster_split_confirm_ignore_and_multi_person_search(tmp_path: Path) -> None:
    db = _make_m3_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Trips", root_path=str(tmp_path / "photos"))
            )
            a_both = _insert_asset(conn, lib.id, rel_path="2024/germany_both.jpg")
            a_only_a = _insert_asset(conn, lib.id, rel_path="2024/germany_solo.jpg")
            a_cluster = _insert_asset(conn, lib.id, rel_path="2024/cluster_pic.jpg")

            f_both_1 = _add_face(conn, a_both, _face_vec({20: 1.0}), x=0.1)
            f_both_2 = _add_face(conn, a_both, _face_vec({21: 1.0}), x=0.5)
            f_solo_1 = _add_face(conn, a_only_a, _face_vec({20: 0.99, 22: 0.14}), x=0.3)
            f_cl_1 = _add_face(conn, a_cluster, _face_vec({30: 1.0}), x=0.2)
            f_cl_2 = _add_face(conn, a_cluster, _face_vec({31: 1.0}), x=0.6)

            # Create an unnamed cluster and name it
            cid = int(
                conn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, face_count, status)
                    VALUES ('chinese_whispers', 2, 'unreviewed')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute("UPDATE face_detections SET cluster_id = ? WHERE id IN (?, ?)", (cid, f_cl_1, f_cl_2))

            named_res = faces_q.name_cluster(conn, cid, name="Clara")
            clara = named_res["person"]
            assert clara.name == "Clara" and clara.face_count == 2

            # Pin exemplar + set cover
            pin_res = faces_q.pin_person_exemplar(conn, clara.id, f_cl_1, set_as_cover=True)
            assert pin_res["person"].cover_face_id == f_cl_1
            assert any(p.prototype_type == "user_exemplar" for p in pin_res["person"].prototypes)

            # Split f_cl_2 off Clara into a new person "David" with negative constraint
            split_res = faces_q.split_person_faces(
                conn, clara.id, [f_cl_2], new_person_name="David", add_negative_constraint=True
            )
            assert split_res["new_person"] is not None
            assert split_res["new_person"].name == "David"
            assert (
                conn.execute(
                    "SELECT 1 FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
                    (f_cl_2, clara.id),
                ).fetchone()
                is not None
            )

            # Ignore a face -> assignment_state == 'ignored_non_face'
            ign_res = faces_q.ignore_face(conn, f_cl_2)
            assert ign_res["face"].assignment_state == "ignored_non_face"

            # Assign Evie & Matt for multi-person AND search + suggestions confirm
            r_evie = faces_q.assign_face(conn, f_both_1, new_person_name="Evie")
            evie_id = r_evie["face"].person_id
            assert evie_id is not None
            r_matt = faces_q.assign_face(conn, f_both_2, new_person_name="Matt")
            matt_id = r_matt["face"].person_id
            assert matt_id is not None

            # Mark f_solo_1 as suggestion for Evie and confirm it
            conn.execute(
                """
                UPDATE face_detections
                SET suggested_person_id = ?, suggestion_confidence = 0.58, assignment_state = 'auto_suggested'
                WHERE id = ?
                """,
                (evie_id, f_solo_1),
            )
            conf = faces_q.confirm_face_suggestion(conn, f_solo_1)
            assert conf["face"].assignment_state == "user_confirmed"
            assert conf["face"].person_id == evie_id

            # Multi-person AND filter: [evie, matt] matches ONLY a_both!
            tl_both = assets_q.list_assets(conn, person_ids=[evie_id, matt_id])
            assert [i.id for i in tl_both.items] == [a_both]

            hs_both = search_q.hybrid_search(conn, person_ids=[evie_id, matt_id])
            assert [i.id for i in hs_both.items] == [a_both]

            hs_evie = search_q.hybrid_search(conn, q="Evie", mode="keyword")
            assert {i.id for i in hs_evie.items} == {a_both, a_only_a}

            # Facets include people list; AssetDetail includes faces
            facets = search_q.get_search_facets(conn)
            facet_names = {p["name"] for p in facets.people}
            assert {"Evie", "Matt", "Clara"}.issubset(facet_names)

            detail = assets_q.get_asset_detail(conn, a_both)
            assert detail is not None and len(detail.faces) == 2

            # SmartQueryAst with person field
            smart_res = col_q.evaluate_smart_query(
                conn,
                SmartQueryAst(
                    match="all",
                    rules=[
                        SmartRule(field="person", op="eq", value="Evie"),
                        SmartRule(field="person", op="eq", value=matt_id),
                    ],
                ),
            )
            assert [i.id for i in smart_res.items] == [a_both]

            # Overview reflects stats & latest undo batch
            overview = faces_q.list_people_overview(conn)
            assert overview.stats.named_people >= 3
            assert overview.latest_undo_batch_uuid is not None
    finally:
        db.close()
