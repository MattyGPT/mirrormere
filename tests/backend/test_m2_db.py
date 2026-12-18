"""Milestone 2 database tests: migration 0002, Pattern A RRF hybrid search, bursts, dedup, collections & On This Day."""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import pytest
from pydantic import ValidationError

from mirrormere.config import get_migrations_dir
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.migrator import apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import dedup_bursts as db_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.models import (
    AssetUpdateRequest,
    CollectionCreate,
    CollectionUpdate,
    LibraryCreate,
    SmartQueryAst,
    SmartRule,
)


def _pack_unit_vec(primary_idx: int, secondary_idx: int | None = None) -> bytes:
    vals = [0.0] * 384
    if secondary_idx is None:
        vals[primary_idx] = 1.0
    else:
        vals[primary_idx] = 0.70710678
        vals[secondary_idx] = 0.70710678
    return struct.pack("384f", *vals)


def _make_m2_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "catalog.db")
    res = db.migrate()
    assert 1 in res.applied_versions and 2 in res.applied_versions
    assert res.current_version >= 2
    return db


def _insert_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    captured_at_utc: str,
    year: int,
    month: int,
    day: int,
    rating: int = 0,
    flag: str = "none",
    media_type: str = "photo",
    sharpness_score: float | None = None,
    burst_group_id: int | None = None,
    has_vlm: int = 0,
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
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, flag, sharpness_score, burst_group_id, has_vlm
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'image/jpeg', 204800, 1700000000000000000,
                4000, 3000, 1.3333, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            lib_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext.lower(),
            media_type,
            captured_at_utc,
            year,
            month,
            day,
            rating,
            flag,
            sharpness_score,
            burst_group_id,
            has_vlm,
        ),
    )
    aid = int(cur.fetchone()["id"])
    assets_q.sync_asset_search_doc(conn, aid)
    return aid


def test_migration_0002_upgrade_from_0001_creates_backup_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    real_migs = get_migrations_dir()

    # Step 1: Apply only 0001
    (migs_dir / "0001_initial_schema.sql").write_text(
        (real_migs / "0001_initial_schema.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    conn = open_write_connection(db_path)
    try:
        r1 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r1.applied_versions == [1]
        assert r1.backup_path is None

        # Step 2: Introduce 0002 and upgrade -> MUST create VACUUM INTO pre-migration backup
        (migs_dir / "0002_milestone2_search_org.sql").write_text(
            (real_migs / "0002_milestone2_search_org.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        r2 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r2.applied_versions == [2]
        assert r2.current_version == 2
        assert r2.backup_path is not None and r2.backup_path.is_file()

        # Verify new columns exist
        cols_docs = {
            r["name"] for r in conn.execute("PRAGMA table_info(asset_search_docs)").fetchall()
        }
        assert {"embedded_doc_sha256", "embedded_model_id"}.issubset(cols_docs)
        cols_pairs = {r["name"] for r in conn.execute("PRAGMA table_info(asset_pairs)").fetchall()}
        assert {"distance", "resolved_state", "resolved_at"}.issubset(cols_pairs)
        cols_mem = {
            r["name"] for r in conn.execute("PRAGMA table_info(memory_dismissals)").fetchall()
        }
        assert "memory_key" in cols_mem

        # Step 3: Re-run -> clean idempotent no-op
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == []
        assert r3.current_version == 2
        assert r3.backup_path is None
    finally:
        conn.close()


def test_incremental_doc_sha256_change_detection(tmp_path: Path) -> None:
    db = _make_m2_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            aid = _insert_asset(
                conn,
                lib.id,
                rel_path="2024/05/IMG_100.jpg",
                captured_at_utc="2024-05-01T10:00:00.000Z",
                year=2024,
                month=5,
                day=1,
            )
            # Re-syncing without any metadata/caption change MUST return False
            assert assets_q.sync_asset_search_doc(conn, aid) is False

            # Updating rating only does not alter search doc text
            assets_q.update_asset(conn, aid, AssetUpdateRequest(rating=4))
            assert assets_q.sync_asset_search_doc(conn, aid) is False

            # Updating user_caption changes composed text -> sync returns True
            conn.execute("UPDATE assets SET user_caption = 'Sunset over Fuji' WHERE id = ?", (aid,))
            assert assets_q.sync_asset_search_doc(conn, aid) is True
            assert assets_q.sync_asset_search_doc(conn, aid) is False
    finally:
        db.close()


def test_pattern_a_rrf_hybrid_search_and_facets(tmp_path: Path) -> None:
    db = _make_m2_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Travel", root_path=str(tmp_path / "photos"))
            )
            a_tokyo_2024 = _insert_asset(
                conn,
                lib.id,
                rel_path="2024/Japan/shibuya.jpg",
                captured_at_utc="2024-10-12T20:15:00.000Z",
                year=2024,
                month=10,
                day=12,
                rating=5,
                flag="pick",
                has_vlm=1,
            )
            a_tokyo_2018 = _insert_asset(
                conn,
                lib.id,
                rel_path="2018/Japan/alley.jpg",
                captured_at_utc="2018-04-04T21:00:00.000Z",
                year=2018,
                month=4,
                day=4,
                rating=5,
                flag="pick",
                has_vlm=1,
            )
            a_munich_2024 = _insert_asset(
                conn,
                lib.id,
                rel_path="2024/Germany/park.jpg",
                captured_at_utc="2024-06-15T14:00:00.000Z",
                year=2024,
                month=6,
                day=15,
                rating=3,
                has_vlm=1,
            )

            mc_vlm = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('llama_server', 'qwen/qwen4-35b-a3b', 'vlm_tag')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )

            for aid, cam, lens, cc, cname, reg, city, summary, tags, sharp in [
                (
                    a_tokyo_2024,
                    "Sony A7IV",
                    "FE 35mm F1.4 GM",
                    "JP",
                    "Japan",
                    "Tokyo",
                    "Tokyo",
                    "Moody rainy neon street in Tokyo at night",
                    '["neon","rain","street"]',
                    "sharp",
                ),
                (
                    a_tokyo_2018,
                    "Sony A7III",
                    "FE 50mm F1.8",
                    "JP",
                    "Japan",
                    "Tokyo",
                    "Tokyo",
                    "Old rainy neon alley in Shinjuku",
                    '["neon","alley"]',
                    "sharp",
                ),
                (
                    a_munich_2024,
                    "Sony A7IV",
                    "FE 35mm F1.4 GM",
                    "DE",
                    "Germany",
                    "Bavaria",
                    "Munich",
                    "Sunny afternoon lawn in English Garden",
                    '["park","sunny"]',
                    "slightly_soft",
                ),
            ]:
                conn.execute(
                    """
                    INSERT INTO asset_metadata (
                        asset_id, camera_make, camera_model, lens_model,
                        date_source, raw_exif_json, extractor_version
                    )
                    VALUES (?, 'Sony', ?, ?, 'exif_original', '{}', 'exiftool-13.55')
                    """,
                    (aid, cam, lens),
                )
                conn.execute(
                    """
                    INSERT INTO asset_locations (
                        asset_id, country_code, country_name, admin1_name, city_name,
                        display_path, source, confidence
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'exif_gps', 1.0)
                    """,
                    (aid, cc, cname, reg, city, f"{cname} > {reg} > {city}"),
                )
                conn.execute(
                    """
                    INSERT INTO vlm_annotations (
                        asset_id, model_config_id, is_active, scene_summary, tags_json,
                        quality_sharpness, quality_exposure, quality_framing, aesthetic_tier,
                        raw_response_json
                    )
                    VALUES (?, ?, 1, ?, ?, ?, 'balanced', 'strong', 5, '{}')
                    """,
                    (aid, mc_vlm, summary, tags, sharp),
                )
                assets_q.sync_asset_search_doc(conn, aid)

            # Upsert 384-d embeddings into vec_text_embeddings + track embedded_doc_sha256
            for aid, year, vec in [
                (a_tokyo_2024, 2024, _pack_unit_vec(0)),
                (a_tokyo_2018, 2018, _pack_unit_vec(0)),
                (a_munich_2024, 2024, _pack_unit_vec(1)),
            ]:
                doc_sha = str(
                    conn.execute(
                        "SELECT doc_sha256 FROM asset_search_docs WHERE asset_id = ?", (aid,)
                    ).fetchone()["doc_sha256"]
                )
                search_q.upsert_text_embedding(
                    conn,
                    asset_id=aid,
                    model_id="BAAI/bge-small-en-v1.5",
                    vector_bytes=vec,
                    doc_sha256=doc_sha,
                    captured_year=year,
                    library_id=lib.id,
                )

        with db.read_conn() as conn:
            # Verify embedded_doc_sha256 was recorded
            row = conn.execute(
                "SELECT doc_sha256, embedded_doc_sha256, embedded_model_id FROM asset_search_docs WHERE asset_id = ?",
                (a_tokyo_2024,),
            ).fetchone()
            assert row["embedded_doc_sha256"] == row["doc_sha256"]
            assert row["embedded_model_id"] == "BAAI/bge-small-en-v1.5"

            # Pattern A Hybrid RRF with BETWEEN year filter + country + rating + tag
            res = search_q.hybrid_search(
                conn,
                q="rainy neon",
                mode="hybrid",
                query_vector=_pack_unit_vec(0),
                year_min=2020,
                year_max=2026,
                country="JP",
                min_rating=4,
                tag="neon",
            )
            assert res.mode == "hybrid"
            assert res.total_count == 1
            assert [i.id for i in res.items] == [a_tokyo_2024]
            assert res.items[0].keyword_rank in (1, 2)
            assert res.items[0].semantic_rank == 1
            assert res.items[0].snippet is not None and "[rainy]" in res.items[0].snippet
            assert res.items[0].score > 0.0
            assert res.query_ms >= 0.0

            # Semantic-only mode respects year BETWEEN pushdown
            sem = search_q.hybrid_search(
                conn,
                mode="semantic",
                query_vector=_pack_unit_vec(0),
                year_min=2017,
                year_max=2019,
            )
            assert sem.mode == "semantic"
            assert [i.id for i in sem.items] == [a_tokyo_2018]

            # Keyword fallback when query_vector is None
            kw = search_q.hybrid_search(conn, q="English Garden", mode="hybrid", query_vector=None)
            assert kw.mode == "keyword"
            assert [i.id for i in kw.items] == [a_munich_2024]

            # Facets reflect indexed metadata
            facets = search_q.get_search_facets(conn)
            assert "Sony A7IV" in facets.cameras
            assert "FE 35mm F1.4 GM" in facets.lenses
            assert facets.countries == ["Germany", "Japan"]
            assert facets.years == [2024, 2018]
            assert "neon" in facets.tags

            # Exercise NumPy BLAS cache path + invalidation on upsert
            orig_thresh = search_q.BLAS_CACHE_THRESHOLD
            try:
                search_q.clear_vector_cache()
                search_q.BLAS_CACHE_THRESHOLD = 1
                blas_res = search_q.hybrid_search(
                    conn,
                    q="rainy neon",
                    mode="hybrid",
                    query_vector=_pack_unit_vec(0),
                    year_min=2020,
                    year_max=2026,
                    country="JP",
                    min_rating=4,
                    tag="neon",
                )
                assert blas_res.mode == "hybrid"
                assert [i.id for i in blas_res.items] == [a_tokyo_2024]
                assert len(search_q._VEC_CACHE) == 1

                # Update a_munich_2024's vector to match query_vector -> cache must invalidate!
                with db.write_tx() as wconn:
                    search_q.upsert_text_embedding(
                        wconn,
                        asset_id=a_munich_2024,
                        model_id="BAAI/bge-small-en-v1.5",
                        vector_bytes=_pack_unit_vec(0),
                        doc_sha256="updated-sha",
                        captured_year=2024,
                        library_id=lib.id,
                    )
                sem_after = search_q.hybrid_search(
                    conn,
                    mode="semantic",
                    query_vector=_pack_unit_vec(0),
                    year_min=2024,
                    year_max=2024,
                    country="DE",
                )
                assert [i.id for i in sem_after.items] == [a_munich_2024]
            finally:
                search_q.BLAS_CACHE_THRESHOLD = orig_thresh
                search_q.clear_vector_cache()
    finally:
        db.close()


def test_burst_collapse_winner_pick_and_non_destructive_duplicates(tmp_path: Path) -> None:
    db = _make_m2_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Action", root_path=str(tmp_path / "photos"))
            )
            bg_id = int(
                conn.execute(
                    """
                    INSERT INTO burst_groups (
                        library_id, started_at_utc, ended_at_utc, frame_count
                    )
                    VALUES (?, '2025-01-01T12:00:00.000Z', '2025-01-01T12:00:02.000Z', 3)
                    RETURNING id
                    """,
                    (lib.id,),
                ).fetchone()["id"]
            )
            f1 = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/burst/B1.jpg",
                captured_at_utc="2025-01-01T12:00:00.000Z",
                year=2025,
                month=1,
                day=1,
                sharpness_score=110.0,
                burst_group_id=bg_id,
            )
            f2 = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/burst/B2.jpg",
                captured_at_utc="2025-01-01T12:00:01.000Z",
                year=2025,
                month=1,
                day=1,
                sharpness_score=420.5,
                burst_group_id=bg_id,
            )
            f3 = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/burst/B3.jpg",
                captured_at_utc="2025-01-01T12:00:02.000Z",
                year=2025,
                month=1,
                day=1,
                sharpness_score=95.0,
                burst_group_id=bg_id,
            )
            solo = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/solo/S1.jpg",
                captured_at_utc="2025-01-02T12:00:00.000Z",
                year=2025,
                month=1,
                day=2,
            )
            dup_copy = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/solo/S1_copy.jpg",
                captured_at_utc="2025-01-02T12:00:00.000Z",
                year=2025,
                month=1,
                day=2,
            )
            conn.execute(
                "UPDATE burst_groups SET best_asset_id = ?, representative_asset_id = ? WHERE id = ?",
                (f2, f2, bg_id),
            )
            pair_id = int(
                conn.execute(
                    """
                    INSERT INTO asset_pairs (
                        primary_asset_id, secondary_asset_id, pair_type,
                        similarity_score, distance
                    )
                    VALUES (?, ?, 'exact_duplicate', 1.0, 0.0)
                    RETURNING id
                    """,
                    (solo, dup_copy),
                ).fetchone()["id"]
            )

        with db.read_conn() as conn:
            expanded = assets_q.list_assets(conn, collapse_bursts=False)
            assert expanded.total_count == 5

            collapsed = assets_q.list_assets(conn, collapse_bursts=True)
            assert collapsed.total_count == 3  # solo + dup_copy + best frame f2 only
            burst_tile = next(i for i in collapsed.items if i.id == f2)
            assert burst_tile.burst_group_id == bg_id
            assert burst_tile.burst_count == 3

            detail = db_q.get_burst_group_detail(conn, bg_id)
            assert detail is not None
            assert detail.group.best_asset_id == f2
            assert [fr.id for fr in detail.frames] == [f1, f2, f3]
            assert [fr.is_best for fr in detail.frames] == [False, True, False]

        # User picks f3 as new burst winner + flags pick
        with db.write_tx() as conn:
            updated_bg = db_q.pick_burst_winner(conn, bg_id, f3, mark_pick=True)
            assert updated_bg is not None
            assert updated_bg.group.best_asset_id == f3
            assert next(fr for fr in updated_bg.frames if fr.id == f3).flag == "pick"

            # Reject picking an asset outside the burst group
            with pytest.raises(ValueError):
                db_q.pick_burst_winner(conn, bg_id, solo)

            # Duplicate listing & non-destructive hide_secondary resolution
            dups = db_q.list_duplicates(conn, pair_type="exact")
            assert dups.total_count == 1
            assert dups.items[0].pair_id == pair_id
            assert dups.items[0].distance == 0.0
            assert dups.items[0].primary_asset.byte_size == 204800
            assert dups.items[0].secondary_asset.byte_size == 204800

            resolved = db_q.resolve_duplicate(conn, pair_id, "hide_secondary")
            assert resolved is not None
            assert resolved.status == "hidden_secondary"

            # Secondary asset is hidden in catalog (NOT deleted from table or disk!)
            sec_status = conn.execute(
                "SELECT status FROM assets WHERE id = ?", (dup_copy,)
            ).fetchone()["status"]
            assert sec_status == "hidden_in_app"

            # Unresolved list is now empty; include_resolved=True still shows it
            assert db_q.list_duplicates(conn).total_count == 0
            assert db_q.list_duplicates(conn, include_resolved=True).total_count == 1
    finally:
        db.close()


def test_collections_smart_ast_injection_rejection_and_on_this_day(tmp_path: Path) -> None:
    db = _make_m2_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Archive", root_path=str(tmp_path / "photos"))
            )
            a1 = _insert_asset(
                conn,
                lib.id,
                rel_path="2021/12/mem_2021.jpg",
                captured_at_utc="2021-12-18T10:00:00.000Z",
                year=2021,
                month=12,
                day=18,
                rating=5,
                flag="pick",
            )
            a2 = _insert_asset(
                conn,
                lib.id,
                rel_path="2023/12/mem_2023.jpg",
                captured_at_utc="2023-12-18T15:00:00.000Z",
                year=2023,
                month=12,
                day=18,
                rating=2,
            )
            a3 = _insert_asset(
                conn,
                lib.id,
                rel_path="2025/07/summer.jpg",
                captured_at_utc="2025-07-04T18:00:00.000Z",
                year=2025,
                month=7,
                day=4,
                rating=4,
            )

            # Manual collection CRUD + fractional reordering
            manual = col_q.create_collection(
                conn, CollectionCreate(name="Favorites", description="Handpicked", kind="manual")
            )
            assert col_q.add_collection_items(conn, manual.id, [a1, a2, a3]) == 3
            col_q.reorder_collection_item(conn, manual.id, asset_id=a3, before_asset_id=a1)
            page = col_q.get_collection_assets(conn, manual.id)
            assert page is not None
            assert [i.id for i in page.items] == [a3, a1, a2]

            assert col_q.remove_collection_items(conn, manual.id, [a2]) == 1
            col_q.update_collection(conn, manual.id, CollectionUpdate(name="Top Picks"))
            refreshed = col_q.get_collection(conn, manual.id)
            assert refreshed is not None
            assert refreshed.name == "Top Picks"
            assert refreshed.asset_count == 2

            # Smart collection AST evaluation
            ast = SmartQueryAst(
                match="all",
                rules=[
                    SmartRule(field="rating", op="gte", value=4),
                    SmartRule(field="year", op="in", value=[2021, 2025]),
                ],
            )
            smart = col_q.create_collection(
                conn,
                CollectionCreate(
                    name="High Rated",
                    kind="smart",
                    smart_query_json=ast.model_dump(),  # accepts JSON object (matching frontend)
                ),
            )
            assert smart.asset_count == 2
            smart_assets = col_q.get_collection_assets(conn, smart.id)
            assert smart_assets is not None
            assert [i.id for i in smart_assets.items] == [a3, a1]

            # Malformed / SQL-injection attempts MUST be rejected cleanly!
            with pytest.raises(ValidationError):
                col_q.evaluate_smart_query(
                    conn,
                    {
                        "match": "all",
                        "rules": [{"field": "rating; DROP TABLE assets;--", "op": "eq", "value": 1}],
                    },
                )
            with pytest.raises(ValidationError):
                col_q.evaluate_smart_query(
                    conn,
                    {
                        "match": "all",
                        "rules": [{"field": "rating", "op": "eq OR 1=1", "value": 1}],
                    },
                )
            with pytest.raises(ValueError):
                col_q.evaluate_smart_query(
                    conn,
                    SmartQueryAst(
                        match="all",
                        rules=[SmartRule(field="rating", op="contains", value="5")],
                    ),
                )

            # On This Day + memory_dismissals
            otd = col_q.get_on_this_day(conn, month=12, day=18, current_year=2026)
            assert [g.year for g in otd.groups] == [2023, 2021]
            assert otd.groups[0].years_ago == 3
            assert otd.groups[0].memory_key == "2023-12-18"

            # Dismiss 2023-12-18 (idempotently) -> only 2021 remains
            assert col_q.dismiss_memory(conn, "2023-12-18") is True
            assert col_q.dismiss_memory(conn, "2023-12-18") is True
            otd_after = col_q.get_on_this_day(conn, month=12, day=18, current_year=2026)
            assert [g.year for g in otd_after.groups] == [2021]
    finally:
        db.close()
