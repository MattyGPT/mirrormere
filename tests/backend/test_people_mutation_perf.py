"""Performance & correctness benchmarks for naming, merging, renaming & undoing large face clusters."""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import faces as faces_q


def _make_app(tmp_path: Path) -> tuple[Any, BootstrapConfig, Database]:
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


def _seed_cluster_with_faces(
    db: Database,
    *,
    root_path: Path,
    cluster_sizes: list[int],
    seed: int = 42,
) -> tuple[list[int], list[list[int]]]:
    """Seed assets, search docs, face_detections, vec_face_embeddings, and unreviewed clusters."""
    root_path.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    total_assets = sum(cluster_sizes)

    cluster_ids: list[int] = []
    cluster_asset_groups: list[list[int]] = []

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("PerfLib", str(root_path.resolve())),
            ).fetchone()["id"]
        )
        mc_id = faces_q.ensure_face_model_config(conn)

        asset_rows = [
            (
                lib_id,
                f"2024/img_{i:05d}.jpg",
                "2024",
                f"img_{i:05d}.jpg",
                f"img_{i:05d}",
                "jpg",
                10_000 + i,
                f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}T12:00:00Z",
                2020 + (i % 6),
                (i % 12) + 1,
                (i % 28) + 1,
            )
            for i in range(total_assets)
        ]
        conn.executemany(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', 4096, ?,
                    4000, 3000, 1.3333, ?, ?, ?, ?)
            """,
            asset_rows,
        )
        all_asset_ids = [
            int(r["id"]) for r in conn.execute("SELECT id FROM assets ORDER BY id ASC").fetchall()
        ]

        # Seed initial asset_search_docs matching sync_asset_search_doc
        doc_rows = []
        for idx, aid in enumerate(all_asset_ids):
            path_text = f"2024/img_{idx:05d}.jpg img_{idx:05d}.jpg"
            doc_rows.append(
                (aid, "", "", "", "", "", "", path_text, "", "", f"initial_sha_{aid}")
            )
        conn.executemany(
            """
            INSERT INTO asset_search_docs (
                asset_id, title_caption, vlm_description, tags_text,
                people_names, location_text, camera_text, path_text, ocr_text,
                transcript_text, doc_sha256
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            doc_rows,
        )

        offset = 0
        for count in cluster_sizes:
            base = rng.standard_normal(512).astype(np.float32)
            base /= np.float32(np.linalg.norm(base))
            embs = base[None, :] + np.float32(0.08) * rng.standard_normal((count, 512)).astype(
                np.float32
            )
            embs /= np.linalg.norm(embs, axis=1, keepdims=True)

            cid = int(
                conn.execute(
                    """
                    INSERT INTO face_clusters (algorithm, face_count, status)
                    VALUES ('chinese_whispers', ?, 'unreviewed')
                    RETURNING id
                    """,
                    (count,),
                ).fetchone()["id"]
            )
            cluster_ids.append(cid)

            group_assets = all_asset_ids[offset : offset + count]
            cluster_asset_groups.append(group_assets)
            offset += count

            face_rows = [
                (
                    group_assets[i],
                    mc_id,
                    0.2,
                    0.2,
                    0.25,
                    0.3,
                    "[[0.25,0.28],[0.38,0.28],[0.31,0.35],[0.27,0.43],[0.36,0.43]]",
                    0.95,
                    0.9 - (i % 10) * 0.01,
                    1,
                    embs[i].tobytes(),
                    cid,
                )
                for i in range(count)
            ]
            conn.executemany(
                """
                INSERT INTO face_detections (
                    asset_id, model_config_id,
                    bbox_x, bbox_y, bbox_w, bbox_h, landmarks_5pt_json,
                    det_score, quality_score, cluster_eligible,
                    embedding_f32, cluster_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                face_rows,
            )

            inserted_faces = conn.execute(
                "SELECT id, asset_id, embedding_f32 FROM face_detections WHERE cluster_id = ? ORDER BY id ASC",
                (cid,),
            ).fetchall()
            conn.execute(
                "UPDATE face_clusters SET representative_face_id = ? WHERE id = ?",
                (int(inserted_faces[0]["id"]), cid),
            )
            conn.executemany(
                """
                INSERT INTO vec_face_embeddings (face_id, embedding, person_id, assignment_state, asset_id)
                VALUES (?, ?, 0, 'unassigned', ?)
                """,
                [
                    (int(r["id"]), r["embedding_f32"], int(r["asset_id"]))
                    for r in inserted_faces
                ],
            )
            # Mark assets has_faces=1
            conn.executemany(
                "UPDATE assets SET has_faces = 1 WHERE id = ?",
                [(aid,) for aid in group_assets],
            )

    return cluster_ids, cluster_asset_groups


def test_name_700_face_cluster_fast_synced_and_batched(tmp_path: Path) -> None:
    """Naming a 700-face cluster must complete in < 500 ms with batched transactions & summary SSE."""
    app, _, db = _make_app(tmp_path)
    (c1,), (group_assets,) = _seed_cluster_with_faces(
        db, root_path=tmp_path / "photos", cluster_sizes=[700]
    )

    # Instrument write_tx calls and SSE publications
    write_tx_count = 0
    real_write_tx = db.write_tx

    @contextmanager
    def _counting_write_tx() -> Any:
        nonlocal write_tx_count
        write_tx_count += 1
        with real_write_tx() as conn:
            yield conn

    db.write_tx = _counting_write_tx  # type: ignore[method-assign]

    published_events: list[tuple[str, dict[str, Any]]] = []
    real_publish = app.state.event_hub.publish

    def _recording_publish(event: str, payload: dict[str, Any]) -> None:
        published_events.append((event, payload))
        real_publish(event, payload)

    app.state.event_hub.publish = _recording_publish  # type: ignore[method-assign]

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            write_tx_count = 0
            published_events.clear()

            t0 = time.perf_counter()
            resp = client.post(
                f"/api/people/clusters/{c1}/name",
                json={"name": "Elena"},
                headers=headers,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert resp.status_code == 200
            body = resp.json()
            assert body["person"]["name"] == "Elena"
            assert body["person"]["face_count"] == 700
            assert body["person"]["asset_count"] == 700
            assert body["batch_uuid"]
            assert elapsed_ms < 500.0, f"Naming 700-face cluster took {elapsed_ms:.1f} ms (>= 500 ms)"

            # Must use 1 main tx + a few chunked background txs, NEVER 700 separate transactions!
            assert 1 <= write_tx_count <= 10, f"Expected chunked write_tx count <= 10, got {write_tx_count}"

            # SSE must emit ONE summary people_updated event and NOT 700 asset_updated events!
            people_events = [p for ev, p in published_events if ev == "people_updated"]
            asset_events = [p for ev, p in published_events if ev == "asset_updated"]
            assert len(people_events) == 1
            assert people_events[0]["action"] == "name_cluster"
            assert people_events[0]["asset_count"] == 700
            assert len(asset_events) == 0

            # Verify Named People overview reflects Elena immediately
            ov = client.get("/api/people").json()
            assert ov["stats"]["named_people"] == 1
            assert ov["stats"]["unnamed_clusters"] == 0
            assert ov["people"][0]["name"] == "Elena"
            assert ov["people"][0]["face_count"] == 700

            # Verify all 700 asset_search_docs.people_names + FTS5 + text_embed jobs are synced
            with db.read_conn() as conn:
                synced_docs = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM asset_search_docs WHERE people_names = 'Elena'"
                    ).fetchone()[0]
                )
                assert synced_docs == 700

                fts_hits = int(
                    conn.execute(
                        'SELECT COUNT(*) FROM fts_assets WHERE fts_assets MATCH \'"Elena"*\''
                    ).fetchone()[0]
                )
                assert fts_hits == 700

                embed_jobs = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE job_type = 'text_embed' AND status = 'queued'"
                    ).fetchone()[0]
                )
                assert embed_jobs == 700

                proto_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM person_prototypes WHERE person_id = ?",
                        (body["person"]["id"],),
                    ).fetchone()[0]
                )
                assert proto_count >= 1
    finally:
        db.close()


def test_merge_rename_and_undo_large_people_fast(tmp_path: Path) -> None:
    """Merging, renaming, and undoing large people stays fast and keeps FTS5/vec consistent."""
    app, _, db = _make_app(tmp_path)
    (c1, c2), _ = _seed_cluster_with_faces(
        db, root_path=tmp_path / "photos", cluster_sizes=[400, 100]
    )

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            r1 = client.post(f"/api/people/clusters/{c1}/name", json={"name": "Elena"}, headers=headers)
            r2 = client.post(f"/api/people/clusters/{c2}/name", json={"name": "Elena Alt"}, headers=headers)
            assert r1.status_code == 200 and r2.status_code == 200
            p1_id = r1.json()["person"]["id"]
            p2_id = r2.json()["person"]["id"]

            # Merge 100-face person into 400-face person
            t_merge = time.perf_counter()
            merged = client.post(
                "/api/people/merge",
                json={"source_person_ids": [p2_id], "target_person_id": p1_id},
                headers=headers,
            )
            merge_ms = (time.perf_counter() - t_merge) * 1000.0
            assert merged.status_code == 200
            assert merged.json()["target_person"]["face_count"] == 500
            assert merge_ms < 500.0, f"Merge 500 faces took {merge_ms:.1f} ms"

            with db.read_conn() as conn:
                assert (
                    int(
                        conn.execute(
                            "SELECT COUNT(*) FROM asset_search_docs WHERE people_names = 'Elena'"
                        ).fetchone()[0]
                    )
                    == 500
                )

            # Rename 500-face person
            t_rename = time.perf_counter()
            renamed = client.patch(
                f"/api/people/{p1_id}",
                json={"name": "Elena Vance"},
                headers=headers,
            )
            rename_ms = (time.perf_counter() - t_rename) * 1000.0
            assert renamed.status_code == 200
            assert renamed.json()["name"] == "Elena Vance"
            assert rename_ms < 500.0, f"Rename 500 faces took {rename_ms:.1f} ms"

            with db.read_conn() as conn:
                assert (
                    int(
                        conn.execute(
                            "SELECT COUNT(*) FROM asset_search_docs WHERE people_names = 'Elena Vance'"
                        ).fetchone()[0]
                    )
                    == 500
                )

            # Undo rename -> restores 'Elena' across all 500 docs
            t_undo = time.perf_counter()
            undone = client.post("/api/people/undo", json={}, headers=headers)
            undo_ms = (time.perf_counter() - t_undo) * 1000.0
            assert undone.status_code == 200
            assert undone.json()["action_type"] == "rename_person"
            assert undo_ms < 500.0, f"Undo rename 500 faces took {undo_ms:.1f} ms"

            with db.read_conn() as conn:
                assert (
                    int(
                        conn.execute(
                            "SELECT COUNT(*) FROM asset_search_docs WHERE people_names = 'Elena'"
                        ).fetchone()[0]
                    )
                    == 500
                )
    finally:
        db.close()


def test_small_cluster_syncs_inline_and_emits_asset_updated(tmp_path: Path) -> None:
    """Small clusters (<= 25 assets) sync inline in 1 write_tx and emit asset_updated SSE."""
    app, _, db = _make_app(tmp_path)
    (c1,), _ = _seed_cluster_with_faces(
        db, root_path=tmp_path / "photos", cluster_sizes=[5]
    )

    write_tx_count = 0
    real_write_tx = db.write_tx

    @contextmanager
    def _counting_write_tx() -> Any:
        nonlocal write_tx_count
        write_tx_count += 1
        with real_write_tx() as conn:
            yield conn

    db.write_tx = _counting_write_tx  # type: ignore[method-assign]

    published_events: list[tuple[str, dict[str, Any]]] = []
    real_publish = app.state.event_hub.publish

    def _recording_publish(event: str, payload: dict[str, Any]) -> None:
        published_events.append((event, payload))
        real_publish(event, payload)

    app.state.event_hub.publish = _recording_publish  # type: ignore[method-assign]

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            write_tx_count = 0
            published_events.clear()

            resp = client.post(
                f"/api/people/clusters/{c1}/name",
                json={"name": "SmallGroup"},
                headers={CSRF_HEADER: csrf},
            )
            assert resp.status_code == 200
            assert write_tx_count == 1
            assert sum(1 for ev, _ in published_events if ev == "people_updated") == 1
            assert sum(1 for ev, _ in published_events if ev == "asset_updated") == 5
    finally:
        db.close()


def test_sync_people_names_doc_sha256_parity(tmp_path: Path) -> None:
    """sync_people_names_for_assets produces bit-for-bit identical doc_sha256 as sync_asset_search_doc."""
    _, _, db = _make_app(tmp_path)
    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES ('L', ?) RETURNING id",
                    (str((tmp_path / "photos").resolve()),),
                ).fetchone()["id"]
            )
            aid = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        width, height, aspect_ratio, user_caption,
                        captured_at_utc, captured_year, captured_month, captured_day
                    )
                    VALUES (?, '2024/beach.jpg', '2024', 'beach.jpg', 'beach', 'jpg',
                            'photo', 'image/jpeg', 1000, 123, 100, 100, 1.0, 'Sunset stroll',
                            '2024-07-04T18:00:00Z', 2024, 7, 4)
                    RETURNING id
                    """,
                    (lib_id,),
                ).fetchone()["id"]
            )
            assets_q.sync_asset_search_doc(conn, aid)

            emb = np.zeros(512, dtype=np.float32)
            emb[0] = 1.0
            f1 = faces_q.upsert_face_detection(
                conn,
                asset_id=aid,
                bbox_x=0.1,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[[0.1, 0.1]] * 5,
                det_score=0.95,
                quality_score=0.9,
                embedding_f32=emb.tobytes(),
            )
            f2 = faces_q.upsert_face_detection(
                conn,
                asset_id=aid,
                bbox_x=0.5,
                bbox_y=0.1,
                bbox_w=0.2,
                bbox_h=0.2,
                landmarks_5pt=[[0.5, 0.1]] * 5,
                det_score=0.95,
                quality_score=0.9,
                embedding_f32=emb.tobytes(),
            )
            p_b = faces_q.create_person(conn, "Zoe")
            p_a = faces_q.create_person(conn, "Alex")
            conn.execute(
                "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed' WHERE id = ?",
                (p_b.id, f1),
            )
            conn.execute(
                "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed' WHERE id = ?",
                (p_a.id, f2),
            )

            changed = assets_q.sync_people_names_for_assets(conn, [aid])
            assert changed == [aid]
            row_fast = conn.execute(
                "SELECT people_names, doc_sha256 FROM asset_search_docs WHERE asset_id = ?",
                (aid,),
            ).fetchone()
            assert row_fast["people_names"] == "Alex Zoe"

            # Calling full sync_asset_search_doc must detect ZERO hash drift!
            assert assets_q.sync_asset_search_doc(conn, aid) is False
    finally:
        db.close()
