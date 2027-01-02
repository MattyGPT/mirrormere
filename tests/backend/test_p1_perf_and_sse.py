"""Comprehensive Phase 1 tests for SQLite read pool, auth debouncing, vector BLAS cache, SSE journal, batch APIs, chunked mobile uploads & video/motion media routes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere import auth as auth_core
from mirrormere.api import events as events_mod
from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import map_ocr as map_ocr_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import visual_search as visual_q
from mirrormere.models import CollectionCreate


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _make_db(tmp_path: Path, *, max_read_conns: int = 8) -> tuple[Database, BootstrapConfig]:
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path, max_read_conns=max_read_conns)
    db.migrate(backups_dir=cfg.backups_dir)
    return db, cfg


def _unit_vec(dim: int, weights: dict[int, float]) -> bytes:
    vec = np.zeros(dim, dtype=np.float32)
    for idx, val in weights.items():
        vec[idx % dim] = float(val)
    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= np.float32(norm)
    return vec.tobytes()


def _insert_lib(conn: sqlite3.Connection, root_path: Path, *, name: str = "Main", role: str = "main") -> int:
    root_path.mkdir(parents=True, exist_ok=True)
    row = conn.execute(
        """
        INSERT INTO libraries (name, root_path, role, is_inbox)
        VALUES (?, ?, ?, ?)
        RETURNING id
        """,
        (name, str(root_path.resolve()), role, 1 if role == "inbox" else 0),
    ).fetchone()
    return int(row["id"])


def _insert_asset(
    conn: sqlite3.Connection,
    lib_id: int,
    *,
    rel_path: str,
    captured_at_utc: str = "2025-06-15T12:00:00.000Z",
    year: int = 2025,
    month: int = 6,
    day: int = 15,
    media_type: str = "photo",
    rating: int = 0,
    flag: str = "none",
    sha256: str | None = None,
    user_caption: str | None = None,
    edit_proxy_rev: int = 0,
    video_proxy_rel_path: str | None = None,
    motion_photo_offset: int | None = None,
) -> int:
    filename = rel_path.rsplit("/", 1)[-1]
    dir_path = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    stem, ext = filename.rsplit(".", 1) if "." in filename else (filename, "jpg")
    mime_type = "video/mp4" if media_type == "video" else "image/jpeg"
    row = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext,
            media_type, mime_type, file_size, mtime_ns,
            width, height, aspect_ratio, sha256,
            captured_at_utc, captured_year, captured_month, captured_day,
            rating, flag, user_caption,
            edit_proxy_rev, video_proxy_rel_path, motion_photo_offset
        )
        VALUES (
            ?, ?, ?, ?, ?, ?,
            ?, ?, 123456, 1750000000000000000,
            4000, 3000, 1.3333, ?,
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?
        )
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
            mime_type,
            sha256,
            captured_at_utc,
            year,
            month,
            day,
            rating,
            flag,
            user_caption,
            edit_proxy_rev,
            video_proxy_rel_path,
            motion_photo_offset,
        ),
    ).fetchone()
    aid = int(row["id"])
    assets_q.sync_asset_search_doc(conn, aid)
    return aid


# ============================================================================
# 1. Bounded SQLite Read Pool
# ============================================================================


def test_bounded_read_pool_cap_reentrancy_and_full_close(tmp_path: Path) -> None:
    db, _ = _make_db(tmp_path, max_read_conns=4)
    seen_conns: set[sqlite3.Connection] = set()
    peak_open = 0
    lock = threading.Lock()
    errors: list[BaseException] = []

    def _worker(idx: int) -> None:
        nonlocal peak_open
        try:
            with db.read_conn() as c1:
                with lock:
                    seen_conns.add(c1)
                    peak_open = max(peak_open, db.open_read_conn_count)
                assert c1.execute("SELECT 1").fetchone()[0] == 1
                # Nested re-entrant read_conn on the same thread must reuse c1 without deadlock
                with db.read_conn() as c2:
                    assert c2 is c1
                    assert c2.execute("SELECT ?", (idx,)).fetchone()[0] == idx
                time.sleep(0.015)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors
    assert 1 <= len(seen_conns) <= 4
    assert peak_open <= 4
    assert db.open_read_conn_count <= 4

    # Database.close() MUST close EVERY read connection across all threads
    db.close()
    assert db.open_read_conn_count == 0
    for conn in seen_conns:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    # Verify :memory: DB still shares _write_conn under _write_lock cleanly
    mem_db = Database(":memory:", max_read_conns=2)
    try:
        with mem_db.write_tx() as wconn:
            wconn.execute("CREATE TABLE t_mem (v INTEGER)")
            wconn.execute("INSERT INTO t_mem (v) VALUES (42)")
        with mem_db.read_conn() as rconn:
            assert rconn.execute("SELECT v FROM t_mem").fetchone()[0] == 42
    finally:
        mem_db.close()


# ============================================================================
# 2. Auth ensure_auth_tables() Transaction Safety & Bearer Debouncing
# ============================================================================


def test_ensure_auth_tables_preserves_active_write_tx_atomicity(tmp_path: Path) -> None:
    db, _ = _make_db(tmp_path)
    try:
        # 1. On a migrated DB (0017 already created auth_*), ensure_auth_tables returns immediately
        #    and NEVER calls executescript() or commits the enclosing BEGIN IMMEDIATE transaction.
        with pytest.raises(RuntimeError, match="abort-tx"), db.write_tx() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value_json) VALUES ('tx_rollback_probe', 'yes')"
            )
            assert conn.in_transaction is True
            auth_core.ensure_auth_tables(conn)
            assert conn.in_transaction is True
            raise RuntimeError("abort-tx")

        with db.read_conn() as conn:
            assert (
                conn.execute(
                    "SELECT value_json FROM app_settings WHERE key = 'tx_rollback_probe'"
                ).fetchone()
                is None
            )

        # 2. Even on a brand-new unmigrated bare SQLite DB, ensure_auth_tables keeps tx atomic
        bare_db = Database(tmp_path / "bare.db")
        try:
            with bare_db.write_tx() as conn:
                assert conn.in_transaction is True
                auth_core.ensure_auth_tables(conn)
                assert conn.in_transaction is True
                tables = {
                    str(r[0])
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'auth_%'"
                    ).fetchall()
                }
                assert tables == {
                    "auth_users",
                    "auth_passkeys",
                    "auth_sessions",
                    "auth_api_tokens",
                    "auth_recovery_codes",
                }
        finally:
            bare_db.close()
    finally:
        db.close()


def test_verify_api_bearer_token_debounces_last_used_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_core.clear_api_token_usage_cache()
    db, _ = _make_db(tmp_path)
    try:
        user = auth_core.create_user(
            db,
            username="alice",
            display_name="Alice",
            password="very-strong-password-123",
            role="admin",
        )
        tok = auth_core.create_api_token(db, user_id=user["id"], name="Phone", scopes="full")
        raw_tok = tok["token"]
        tok_id = tok["id"]

        fake_clock = [1000.0]
        monkeypatch.setattr(auth_core.time, "monotonic", lambda: fake_clock[0])

        write_tx_calls = 0
        orig_write_tx = db.write_tx

        def _counting_write_tx():
            nonlocal write_tx_calls
            write_tx_calls += 1
            return orig_write_tx()

        monkeypatch.setattr(db, "write_tx", _counting_write_tx)

        # 30 rapid thumbnail fetches within 60s -> ZERO SQLite write_tx calls!
        for i in range(30):
            fake_clock[0] = 1000.0 + i * 1.5
            principal = auth_core.verify_api_bearer_token(
                db, raw_tok, client_ip="203.0.113.10"
            )
            assert principal is not None
            assert principal.token_id == tok_id

        assert write_tx_calls == 0

        # Settings API list_api_tokens overlays the pending in-memory last_used_at / last_ip immediately
        listed = auth_core.list_api_tokens(db, user["id"])
        assert len(listed) == 1
        assert listed[0]["last_ip"] == "203.0.113.10"
        assert listed[0]["last_used_at"] is not None

        # Advance monotonic clock past 60s -> next verify flushes once off the hot path
        fake_clock[0] = 1070.0
        principal2 = auth_core.verify_api_bearer_token(
            db, raw_tok, client_ip="198.51.100.42"
        )
        assert principal2 is not None
        auth_core.wait_for_token_usage_flushes(timeout=3.0)

        assert write_tx_calls == 1
        with db.read_conn() as conn:
            row = conn.execute(
                "SELECT last_used_at, last_ip FROM auth_api_tokens WHERE id = ?",
                (tok_id,),
            ).fetchone()
            assert row["last_used_at"] is not None
            assert row["last_ip"] == "198.51.100.42"
    finally:
        auth_core.clear_api_token_usage_cache()
        db.close()


# ============================================================================
# 3. Vector BLAS Cache (Revision, Singleflight, Float16) & Starvation Fix
# ============================================================================


def test_blas_cache_revision_no_thrash_singleflight_and_float16_accuracy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()
    db, _ = _make_db(tmp_path, max_read_conns=4)

    rng = np.random.default_rng(42)
    text_vecs: dict[int, np.ndarray] = {}
    vis_vecs: dict[int, np.ndarray] = {}

    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            aids: list[int] = []
            for i in range(25):
                aid = _insert_asset(conn, lib_id, rel_path=f"2025/img_{i:03d}.jpg")
                aids.append(aid)

                tv = rng.standard_normal(384).astype(np.float32)
                tv /= np.linalg.norm(tv)
                text_vecs[aid] = tv
                search_q.upsert_text_embedding(
                    conn,
                    asset_id=aid,
                    model_id="BAAI/bge-small-en-v1.5",
                    vector_bytes=tv.tobytes(),
                    doc_sha256=f"sha-{i}",
                    captured_year=2025,
                    library_id=lib_id,
                )

                vv = rng.standard_normal(512).astype(np.float32)
                vv /= np.linalg.norm(vv)
                vis_vecs[aid] = vv
                visual_q.upsert_image_embedding(
                    conn,
                    asset_id=aid,
                    model_id="Qdrant/clip-ViT-B-32-vision",
                    vector_bytes=vv.tobytes(),
                    captured_year=2025,
                    library_id=lib_id,
                )

        monkeypatch.setattr(search_q, "BLAS_CACHE_THRESHOLD", 5)
        monkeypatch.setattr(visual_q, "VISUAL_BLAS_CACHE_THRESHOLD", 5)

        # 1. Singleflight test: 8 concurrent cold searches trigger ONLY 1 load each!
        text_loads = 0
        vis_loads = 0
        real_load_text = search_q._load_vector_cache_entry
        real_load_vis = visual_q._load_visual_cache_entry

        def _slow_load_text(conn: sqlite3.Connection, stamp: tuple[int, int]):
            nonlocal text_loads
            text_loads += 1
            time.sleep(0.05)
            return real_load_text(conn, stamp)

        def _slow_load_vis(conn: sqlite3.Connection, stamp: tuple[int, int]):
            nonlocal vis_loads
            vis_loads += 1
            time.sleep(0.05)
            return real_load_vis(conn, stamp)

        monkeypatch.setattr(search_q, "_load_vector_cache_entry", _slow_load_text)
        monkeypatch.setattr(visual_q, "_load_visual_cache_entry", _slow_load_vis)

        barrier = threading.Barrier(8)
        results_t: list[Any] = []
        results_v: list[Any] = []

        def _race_load() -> None:
            barrier.wait()
            with db.read_conn() as rconn:
                results_t.append(search_q._get_blas_cache_entry(rconn))
                results_v.append(visual_q._get_visual_blas_cache_entry(rconn))

        threads = [threading.Thread(target=_race_load) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        assert text_loads == 1, f"Expected singleflight 1 text load, got {text_loads}"
        assert vis_loads == 1, f"Expected singleflight 1 visual load, got {vis_loads}"
        assert results_t[0].embeddings.dtype == np.float16
        assert results_v[0].embeddings.dtype == np.float16

        # 2. Verify float16 chunked SGEMV preserves exact float32 top-10 ranking
        q_text = text_vecs[aids[7]]
        expected_text_order = sorted(aids, key=lambda a: -float(np.dot(text_vecs[a], q_text)))[:10]
        got_text_hits = search_q._blas_top_k(results_t[0], q_text.tobytes(), k=10)
        assert [aid for aid, _, _ in got_text_hits] == expected_text_order

        q_vis = vis_vecs[aids[12]]
        expected_vis_order = sorted(aids, key=lambda a: -float(np.dot(vis_vecs[a], q_vis)))[:10]
        got_vis_hits = visual_q._visual_blas_top_k(results_v[0], q_vis, top_k=10)
        assert [aid for aid, _ in got_vis_hits] == expected_vis_order

        # Also verify find_visually_similar works seamlessly with float16 cache matrix
        with db.read_conn() as rconn:
            sim_resp = visual_q.find_visually_similar(rconn, aids[12], limit=5, blas_threshold=5)
            assert [it.id for it in sim_resp.items] == expected_vis_order[1:6]

        # 3. Unrelated writes on other tables (which bump PRAGMA data_version!) MUST NOT thrash cache!
        for step in range(5):
            with db.write_tx() as wconn:
                wconn.execute("UPDATE assets SET rating = ? WHERE id = ?", ((step % 5) + 1, aids[0]))
            with db.read_conn() as rconn:
                assert search_q._get_blas_cache_entry(rconn) is results_t[0]
                assert visual_q._get_visual_blas_cache_entry(rconn) is results_v[0]

        assert text_loads == 1
        assert vis_loads == 1

        # 4. Upserting an embedding bumps explicit revision -> reloads exactly once!
        with db.write_tx() as wconn:
            new_vec = _unit_vec(384, {0: 1.0})
            search_q.upsert_text_embedding(
                wconn,
                asset_id=aids[0],
                model_id="BAAI/bge-small-en-v1.5",
                vector_bytes=new_vec,
                doc_sha256="updated-sha",
                captured_year=2025,
                library_id=lib_id,
            )
        with db.read_conn() as rconn:
            reloaded = search_q._get_blas_cache_entry(rconn)
            assert reloaded is not results_t[0]
        assert text_loads == 2
        assert vis_loads == 1
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


def test_post_filter_topk_starvation_eliminated_both_blas_and_vec0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """300 France distractors rank above 3 Japan photos globally (>250); filtered search MUST return all 3 Japan photos."""
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()
    db, _ = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            q_text = _unit_vec(384, {0: 1.0})
            q_vis = _unit_vec(512, {0: 1.0})

            # 280 high-similarity distractors in France (strictly > _RRF_CANDIDATE_LIMIT = 250)
            for i in range(280):
                aid = _insert_asset(
                    conn, lib_id, rel_path=f"2025/fr_{i:03d}.jpg", user_caption="bright beach sunset"
                )
                conn.execute(
                    """
                    INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                    VALUES (?, 'FR', 'France', 'Nice', 'France > Nice', 'exif_gps')
                    """,
                    (aid,),
                )
                vec_t = _unit_vec(384, {0: 1.0, 1: 0.01 + i * 1e-4})
                vec_v = _unit_vec(512, {0: 1.0, 1: 0.01 + i * 1e-4})
                search_q.upsert_text_embedding(
                    conn,
                    asset_id=aid,
                    model_id="BAAI/bge-small-en-v1.5",
                    vector_bytes=vec_t,
                    doc_sha256=f"fr-{i}",
                    captured_year=2025,
                    library_id=lib_id,
                )
                visual_q.upsert_image_embedding(
                    conn,
                    asset_id=aid,
                    model_id="Qdrant/clip-ViT-B-32-vision",
                    vector_bytes=vec_v,
                    captured_year=2025,
                    library_id=lib_id,
                )

            # 3 selective target photos in Japan with lower similarity (would be ranks 281-283 globally!)
            jp_ids: list[int] = []
            for rank_idx, orth_weight in enumerate((0.5, 1.0, 2.0)):
                aid = _insert_asset(
                    conn,
                    lib_id,
                    rel_path=f"2025/jp_{rank_idx}.jpg",
                    rating=5,
                    flag="pick",
                    user_caption="bright beach sunset kyoto",
                )
                jp_ids.append(aid)
                conn.execute(
                    """
                    INSERT INTO asset_locations (asset_id, country_code, country_name, city_name, display_path, source)
                    VALUES (?, 'JP', 'Japan', 'Kyoto', 'Japan > Kyoto', 'exif_gps')
                    """,
                    (aid,),
                )
                search_q.upsert_text_embedding(
                    conn,
                    asset_id=aid,
                    model_id="BAAI/bge-small-en-v1.5",
                    vector_bytes=_unit_vec(384, {0: 1.0, 2: orth_weight}),
                    doc_sha256=f"jp-{rank_idx}",
                    captured_year=2025,
                    library_id=lib_id,
                )
                visual_q.upsert_image_embedding(
                    conn,
                    asset_id=aid,
                    model_id="Qdrant/clip-ViT-B-32-vision",
                    vector_bytes=_unit_vec(512, {0: 1.0, 2: orth_weight}),
                    captured_year=2025,
                    library_id=lib_id,
                )

        # Verify BOTH BLAS-cached (>threshold) AND small-DB (<=threshold) paths never starve!
        for threshold in (10, 10_000):
            search_q.clear_vector_cache()
            visual_q.clear_visual_vector_cache()
            monkeypatch.setattr(search_q, "BLAS_CACHE_THRESHOLD", threshold)
            monkeypatch.setattr(visual_q, "VISUAL_BLAS_CACHE_THRESHOLD", threshold)

            with db.read_conn() as rconn:
                sem_text = search_q.hybrid_search(
                    rconn,
                    mode="semantic",
                    query_vector=q_text,
                    country="JP",
                    min_rating=5,
                    flag="pick",
                )
                assert [it.id for it in sem_text.items] == jp_ids

                sem_vis = search_q.hybrid_search(
                    rconn,
                    mode="semantic",
                    visual_query_vector=q_vis,
                    country="JP",
                )
                assert [it.id for it in sem_vis.items] == jp_ids

                hyb = search_q.hybrid_search(
                    rconn,
                    q="bright beach sunset",
                    mode="hybrid",
                    query_vector=q_text,
                    visual_query_vector=q_vis,
                    country="JP",
                )
                assert [it.id for it in hyb.items] == jp_ids
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


def test_folder_dir_path_normalization_enables_global_hybrid_search(tmp_path: Path) -> None:
    """User-reported case: searching "evie's birthday" surfaces photos in folder "2025/Evie's 11th birthday"."""
    db, _ = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            evie_id = _insert_asset(
                conn,
                lib_id,
                rel_path="2025/Evie's 11th birthday/IMG_001.jpg",
            )
            _insert_asset(
                conn,
                lib_id,
                rel_path="2025/Winter Cabin/IMG_002.jpg",
            )

        with db.read_conn() as rconn:
            for query in ("evie's birthday", "evies birthday", "evie birthday"):
                res = search_q.hybrid_search(rconn, q=query, mode="keyword")
                assert [it.id for it in res.items] == [evie_id], f"Failed for query {query!r}"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_search_route_offloads_hybrid_search_to_worker_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg = _make_db(tmp_path)
    loop_tid = threading.get_ident()
    search_tids: list[int] = []
    real_hybrid = search_q.hybrid_search

    def _spy_hybrid(*args: Any, **kwargs: Any):
        search_tids.append(threading.get_ident())
        return real_hybrid(*args, **kwargs)

    monkeypatch.setattr(search_q, "hybrid_search", _spy_hybrid)

    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 51000)),
            base_url="http://127.0.0.1:8742",
        ) as client:
            resp = await client.get("/api/search", params={"mode": "hybrid"})
            assert resp.status_code == 200
        assert len(search_tids) == 1
        assert search_tids[0] != loop_tid, "hybrid_search must run off the asyncio event loop thread"
    finally:
        db.close()


# ============================================================================
# 4. Cross-Process SSE Event Journal, Last-Event-ID & Pipeline Unblocking
# ============================================================================


def test_event_journal_publish_prune_and_valid_sse_events(tmp_path: Path) -> None:
    assert {
        "asset_deleted",
        "exif_write_progress",
        "denoise_progress",
        "import_progress",
    }.issubset(events_mod.VALID_SSE_EVENTS)

    assert (
        events_mod.format_sse_message("denoise_progress", {"pct": 50}, event_id=42)
        == 'id: 42\nevent: denoise_progress\ndata: {"pct":50}\n\n'
    )
    assert (
        events_mod.format_sse_message("theme_updated", {"source": "omarchy"})
        == 'event: theme_updated\ndata: {"source":"omarchy"}\n\n'
    )

    db, _ = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            last_seq = 0
            for i in range(2_025):
                last_seq = events_mod.publish_journal_event(
                    conn, "scan_progress", {"i": i}
                )
            assert last_seq == 2_025
            count = int(conn.execute("SELECT COUNT(*) FROM event_journal").fetchone()[0])
            assert count == events_mod.EVENT_JOURNAL_MAX_ROWS == 2_000
            min_seq = int(conn.execute("SELECT MIN(seq) FROM event_journal").fetchone()[0])
            assert min_seq == 26
    finally:
        db.close()


@pytest.mark.asyncio
async def test_sse_last_event_id_replay_and_cross_process_journal_tailing(tmp_path: Path) -> None:
    db, cfg = _make_db(tmp_path)
    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.03,
        sse_keepalive_sec=5.0,
        use_keyring=False,
    )

    try:
        with db.write_tx() as conn:
            s1 = events_mod.publish_journal_event(conn, "scan_progress", {"step": 1})
            s2 = events_mod.publish_journal_event(conn, "denoise_progress", {"asset_id": 10, "pct": 40})
            s3 = events_mod.publish_journal_event(conn, "import_progress", {"copied": 3, "total": 10})
            assert (s1, s2, s3) == (1, 2, 3)

        async with app.router.lifespan_context(app):
            chunks: list[str] = []
            got_replay = asyncio.Event()
            got_live = asyncio.Event()
            disconnect = asyncio.Event()

            async def _receive() -> dict[str, Any]:
                await disconnect.wait()
                return {"type": "http.disconnect"}

            async def _send(message: dict[str, Any]) -> None:
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                elif message["type"] == "http.response.body":
                    text = message.get("body", b"").decode("utf-8")
                    if text:
                        chunks.append(text)
                        joined_now = "".join(chunks)
                        if f"id: {s3}\n" in joined_now:
                            got_replay.set()
                        if "id: 4\n" in joined_now:
                            got_live.set()
                            disconnect.set()

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/api/events",
                "raw_path": b"/api/events",
                "query_string": b"",
                "headers": [
                    (b"host", b"127.0.0.1:8742"),
                    (b"last-event-id", str(s1).encode("ascii")),
                ],
                "client": ("127.0.0.1", 51001),
                "server": ("127.0.0.1", 8742),
            }

            asgi_task = asyncio.create_task(app(scope, _receive, _send))
            # 1. Replayed events s2 and s3 arrive immediately via Last-Event-ID
            await asyncio.wait_for(got_replay.wait(), timeout=2.0)
            # Let broadcaster initialize its journal cursor on first tick
            await asyncio.sleep(0.08)

            # 2. Simulate separate worker process publishing seq=4 to event_journal
            with db.write_tx() as conn:
                s4 = events_mod.publish_journal_event(
                    conn, "asset_updated", {"asset_id": 10, "edit_proxy_rev": 2}
                )
                assert s4 == 4

            await asyncio.wait_for(got_live.wait(), timeout=3.0)
            # Trigger clean stream termination
            app.state.event_hub.close()
            await asyncio.wait_for(asgi_task, timeout=2.0)

        joined = "".join(chunks)
        assert f"id: {s1}\n" not in joined
        assert f"id: {s2}\nevent: denoise_progress" in joined
        assert f"id: {s3}\nevent: import_progress" in joined
        assert f"id: {s4}\nevent: asset_updated" in joined
        assert joined.count(f"id: {s2}\n") == 1
        assert joined.count(f"id: {s3}\n") == 1
        assert joined.count(f"id: {s4}\n") == 1
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_mutation_routes_do_not_block_asyncio_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, cfg = _make_db(tmp_path)
    loop_tid = threading.get_ident()
    mutation_tids: list[int] = []
    real_pause = jobs_q.pause_lane

    def _spy_pause(conn: sqlite3.Connection, lane: str) -> bool:
        mutation_tids.append(threading.get_ident())
        return real_pause(conn, lane)

    monkeypatch.setattr(jobs_q, "pause_lane", _spy_pause)

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="csrf-p1-pipe",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 51002)),
            base_url="http://127.0.0.1:8742",
        ) as client:
            resp = await client.post(
                "/api/pipeline/lanes/vlm_local/pause",
                headers={CSRF_HEADER: "csrf-p1-pipe"},
            )
            assert resp.status_code == 200
        assert len(mutation_tids) == 1
        assert mutation_tids[0] != loop_tid
    finally:
        db.close()


# ============================================================================
# 5. Ghost-Vector Cleanup, Batch Patch, /api/assets/ids, V5 Media Fields,
#    Sargable edits_cloud, Chunked Mobile Uploads & Video/Motion Media Routes
# ============================================================================


def test_mark_assets_deleted_cleans_ghost_vectors_and_rtree_and_bumps_revisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    search_q.clear_vector_cache()
    visual_q.clear_visual_vector_cache()
    db, _ = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            a_keep = _insert_asset(conn, lib_id, rel_path="2025/keep.jpg")
            a_del = _insert_asset(conn, lib_id, rel_path="2025/delete_me.jpg")

            for aid, axis in ((a_keep, 1), (a_del, 0)):
                search_q.upsert_text_embedding(
                    conn,
                    asset_id=aid,
                    model_id="BAAI/bge-small-en-v1.5",
                    vector_bytes=_unit_vec(384, {axis: 1.0}),
                    doc_sha256=f"sha-{aid}",
                    captured_year=2025,
                    library_id=lib_id,
                )
                visual_q.upsert_image_embedding(
                    conn,
                    asset_id=aid,
                    model_id="Qdrant/clip-ViT-B-32-vision",
                    vector_bytes=_unit_vec(512, {axis: 1.0}),
                    captured_year=2025,
                    library_id=lib_id,
                )
                map_ocr_q.upsert_asset_gps_rtree(conn, aid, 35.68, 139.76)

            conn.execute(
                """
                INSERT INTO vec_video_keyframes (keyframe_id, asset_id, timestamp_sec, embedding)
                VALUES (99, ?, 2.5, ?)
                """,
                (a_del, _unit_vec(512, {0: 1.0})),
            )
            t_rev_before = search_q.get_text_embedding_revision(conn)
            v_rev_before = visual_q.get_visual_embedding_revision(conn)

        monkeypatch.setattr(search_q, "BLAS_CACHE_THRESHOLD", 1)
        monkeypatch.setattr(visual_q, "VISUAL_BLAS_CACHE_THRESHOLD", 1)
        with db.read_conn() as rconn:
            # Warm both BLAS caches so deleted asset is currently resident
            assert search_q._get_blas_cache_entry(rconn) is not None
            assert visual_q._get_visual_blas_cache_entry(rconn) is not None

        with db.write_tx() as conn:
            assets_q.mark_assets_deleted(
                conn,
                deleted_items=[
                    {
                        "asset_id": a_del,
                        "library_id": lib_id,
                        "rel_path": "2025/delete_me.jpg",
                        "library_role": "main",
                        "trash_path": "",
                    }
                ],
            )
            assert search_q.get_text_embedding_revision(conn) > t_rev_before
            assert visual_q.get_visual_embedding_revision(conn) > v_rev_before

        with db.read_conn() as rconn:
            for tbl in (
                "vec_text_embeddings",
                "vec_image_embeddings",
                "vec_video_keyframes",
                "rtree_asset_gps",
            ):
                cnt = int(
                    rconn.execute(
                        f"SELECT COUNT(*) FROM {tbl} WHERE asset_id = ?", (a_del,)
                    ).fetchone()[0]
                )
                assert cnt == 0, f"Ghost row remained in {tbl}"

            res = search_q.hybrid_search(
                rconn,
                mode="semantic",
                query_vector=_unit_vec(384, {0: 1.0}),
                visual_query_vector=_unit_vec(512, {0: 1.0}),
            )
            assert a_del not in {it.id for it in res.items}
    finally:
        search_q.clear_vector_cache()
        visual_q.clear_visual_vector_cache()
        db.close()


def test_batch_patch_assets_ids_endpoint_and_v5_proxy_urls(tmp_path: Path) -> None:
    db, cfg = _make_db(tmp_path)
    app = create_app(
        config=cfg,
        db=db,
        csrf_token="csrf-batch",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            folder_a_ids: list[int] = []
            for i in range(160):
                folder_a_ids.append(
                    _insert_asset(
                        conn,
                        lib_id,
                        rel_path=f"Trip/Japan/IMG_{i:04d}.jpg",
                        edit_proxy_rev=3 if i == 0 else 0,
                        video_proxy_rel_path="01/1.mp4" if i == 0 else None,
                        motion_photo_offset=4096 if i == 0 else None,
                    )
                )
            folder_b_id = _insert_asset(conn, lib_id, rel_path="Home/IMG_9999.jpg")
            col = col_q.create_collection(conn, CollectionCreate(name="Share Trip", kind="manual"))
            col_q.add_collection_items(conn, col.id, folder_a_ids[:135])

        with TestClient(app) as client:
            # 1. GET /api/assets/ids returns ALL 161 IDs (no 80/120 page truncation!)
            all_ids = client.get("/api/assets/ids")
            assert all_ids.status_code == 200
            assert all_ids.json()["total_count"] == 161
            assert len(all_ids.json()["asset_ids"]) == 161
            assert all_ids.json()["truncated"] is False

            # Folder & collection filtering on /api/assets/ids
            jp_ids = client.get("/api/assets/ids", params={"folder_path": "Trip/Japan"})
            assert jp_ids.status_code == 200
            assert set(jp_ids.json()["asset_ids"]) == set(folder_a_ids)

            col_ids = client.get("/api/assets/ids", params={"collection_id": col.id})
            assert col_ids.status_code == 200
            assert len(col_ids.json()["asset_ids"]) == 135

            # 2. PATCH /api/assets/batch updates 50 assets in ONE transaction
            target_batch = folder_a_ids[:50]
            patch_resp = client.patch(
                "/api/assets/batch",
                headers={CSRF_HEADER: "csrf-batch"},
                json={"asset_ids": target_batch, "rating": 5, "flag": "pick"},
            )
            assert patch_resp.status_code == 200, patch_resp.text
            body = patch_resp.json()
            assert body["updated_count"] == 50
            assert set(body["updated_ids"]) == set(target_batch)

            picked_ids = client.get("/api/assets/ids", params={"min_rating": 5, "flag": "pick"})
            assert set(picked_ids.json()["asset_ids"]) == set(target_batch)

            # 3. edit_proxy_rev appends ?v=3 when > 0 and omits ?v= when 0
            d_edited = client.get(f"/api/assets/{folder_a_ids[0]}").json()
            assert d_edited["micro_url"] == f"/media/proxy/{folder_a_ids[0]}/micro_320?v=3"
            assert d_edited["grid_url"] == f"/media/proxy/{folder_a_ids[0]}/grid_640?v=3"
            assert d_edited["loupe_url"] == f"/media/proxy/{folder_a_ids[0]}/loupe_2560?v=3"

            d_plain = client.get(f"/api/assets/{folder_b_id}").json()
            assert d_plain["micro_url"] == f"/media/proxy/{folder_b_id}/micro_320"
            assert d_plain["grid_url"] == f"/media/proxy/{folder_b_id}/grid_640"
            assert d_plain["loupe_url"] == f"/media/proxy/{folder_b_id}/loupe_2560"

        # 4. Verify v5 media fields extraction directly (works pre-merge and post-merge)
        with db.read_conn() as conn:
            row0 = conn.execute(
                "SELECT id, edit_proxy_rev, video_proxy_rel_path, motion_photo_offset FROM assets WHERE id = ?",
                (folder_a_ids[0],),
            ).fetchone()
            v5 = assets_q._extract_v5_media_fields(row0, folder_a_ids[0])
            assert v5["edit_proxy_rev"] == 3
            assert v5["video_proxy_url"] == f"/media/video-proxy/{folder_a_ids[0]}"
            assert v5["has_motion_photo"] is True
            assert v5["motion_video_url"] == f"/media/motion-video/{folder_a_ids[0]}"
    finally:
        db.close()


def test_edits_cloud_caches_pragma_and_uses_sargable_queries(tmp_path: Path) -> None:
    edits_q.clear_edits_cloud_schema_cache()
    db, _ = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib_id = _insert_lib(conn, tmp_path / "photos")
            a1 = _insert_asset(conn, lib_id, rel_path="2025/a1.jpg")
            a2 = _insert_asset(conn, lib_id, rel_path="2025/a2.jpg")

            # Seed an approval for bulk cloud_vlm_tag + 500 queued bulk jobs
            bulk_ap = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('batch', 'cloud_vlm_tag', 'gemini', 'gemini-3.8-flash', 500,
                            '[]', 0.5, 1.0, 'approved')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            bulk_rows = [
                (f"bulk:vlm:{i}", bulk_ap, f'{{"asset_id":{10000 + i}}}')
                for i in range(500)
            ]
            conn.executemany(
                """
                INSERT INTO jobs (lane, job_type, dedupe_key, approval_id, payload_json, status)
                VALUES ('cloud_optin', 'cloud_vlm_tag', ?, ?, ?, 'queued')
                """,
                bulk_rows,
            )

            # Seed 1 direct single-asset cloud_edit_propose job for a1
            edit_ap = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd,
                        instruction_prompt, status
                    )
                    VALUES ('asset', 'cloud_edit_propose', 'gemini', 'gemini-4-neon', 1,
                            ?, 0.01, 0.05, 'Warm golden hour', 'approved')
                    RETURNING id
                    """,
                    (json.dumps([a1]),),
                ).fetchone()["id"]
            )
            jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_edit_propose",
                dedupe_key=f"cloud_edit:{a1}",
                asset_id=a1,
                approval_id=edit_ap,
                payload={"asset_ids": [a1], "provider": "gemini", "model_id": "gemini-4-neon"},
            )

            # Seed 1 multi-asset cloud_burst_score job covering [a1, a2] with j.asset_id = NULL
            burst_ap = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, provider, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('burst', 'cloud_burst_score', 'gemini', 'gemini-4-neon', 2,
                            ?, 0.02, 0.05, 'approved')
                    RETURNING id
                    """,
                    (json.dumps([a1, a2]),),
                ).fetchone()["id"]
            )
            jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_burst_score",
                dedupe_key="cloud_burst:1",
                asset_id=None,
                approval_id=burst_ap,
                payload={"asset_ids": [a1, a2], "provider": "gemini", "model_id": "gemini-4-neon"},
            )

            # Seed ai_usage_ledger across three months to verify sargable range bounds
            for ts, cost in (
                ("2026-11-30T23:59:59.999Z", 5.0),
                ("2026-12-01T00:00:00.000Z", 1.25),
                ("2026-12-31T23:59:59.999Z", 2.75),
                ("2027-01-01T00:00:00.000Z", 9.0),
            ):
                conn.execute(
                    """
                    INSERT INTO ai_usage_ledger (
                        approval_id, provider, model_id, operation_type,
                        estimated_cost_usd, status, created_at
                    )
                    VALUES (?, 'gemini', 'gemini-4-neon', 'cloud_edit_propose', ?, 'succeeded', ?)
                    """,
                    (edit_ap, cost, ts),
                )

        with db.read_conn() as rconn:
            executed_sql: list[str] = []
            rconn.set_trace_callback(executed_sql.append)
            try:
                for _ in range(10):
                    j_a1 = edits_q.list_active_cloud_jobs_for_asset(rconn, a1)
                    j_a2 = edits_q.list_active_cloud_jobs_for_asset(rconn, a2)
                    assert {j.job_type for j in j_a1} == {"cloud_edit_propose", "cloud_burst_score"}
                    assert [j.job_type for j in j_a2] == ["cloud_burst_score"]

                summary_dec = edits_q.get_cloud_spend_summary(rconn, month_utc="2026-12")
                assert summary_dec.monthly_spent_usd == pytest.approx(4.0, abs=1e-6)
                assert summary_dec.total_calls == 2
            finally:
                rconn.set_trace_callback(None)

            pragma_calls = [s for s in executed_sql if "PRAGMA table_info(ai_approvals)" in s]
            assert len(pragma_calls) == 1, f"Expected 1 cached PRAGMA call, got {len(pragma_calls)}"
            assert not any("json_extract" in s.lower() for s in executed_sql)
            assert not any("substr(created_at" in s.lower() for s in executed_sql)

            # Verify EXPLAIN QUERY PLAN uses idx_jobs_asset on direct lookup
            plan = rconn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT j.id FROM jobs j
                WHERE j.asset_id = ? AND j.lane = 'cloud_optin' AND j.status IN ('queued', 'leased', 'running')
                """,
                (a1,),
            ).fetchall()
            plan_text = " ".join(str(r["detail"]) for r in plan)
            assert "idx_jobs_asset" in plan_text
    finally:
        edits_q.clear_edits_cloud_schema_cache()
        db.close()


def test_mobile_sargable_sha256_and_resumable_chunked_uploads(tmp_path: Path) -> None:
    db, cfg = _make_db(tmp_path)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    existing_payload = b"already-archived-video-bytes"
    existing_sha = hashlib.sha256(existing_payload).hexdigest()

    with db.write_tx() as conn:
        lib_id = _insert_lib(conn, inbox_dir, name="Inbox", role="inbox")
        _insert_asset(
            conn,
            lib_id,
            rel_path="existing.mp4",
            media_type="video",
            sha256=existing_sha,
        )

    # Confirm index-backed SHA-256 plan
    with db.read_conn() as rconn:
        plan = rconn.execute(
            "EXPLAIN QUERY PLAN SELECT id, rel_path FROM assets WHERE sha256 = ? LIMIT 1",
            (existing_sha,),
        ).fetchall()
        assert "idx_assets_sha256" in " ".join(str(r["detail"]) for r in plan)

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="csrf-mobile",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    headers = {CSRF_HEADER: "csrf-mobile"}

    try:
        with TestClient(app) as client:
            # Uppercase hash input normalized cleanly and hits idx_assets_sha256
            chk = client.post(
                "/api/mobile/check-hashes",
                headers=headers,
                json={"sha256s": [existing_sha.upper(), "a" * 64]},
            )
            assert chk.status_code == 200
            assert chk.json()["existing"] == [existing_sha]
            assert chk.json()["missing"] == ["a" * 64]

            # Init duplicate short-circuits immediately
            dup_init = client.post(
                "/api/mobile/uploads/init",
                headers=headers,
                json={
                    "filename": "VID_DUP.mp4",
                    "total_bytes": len(existing_payload),
                    "sha256": existing_sha.upper(),
                },
            )
            assert dup_init.status_code == 200
            assert dup_init.json()["status"] == "duplicate"

            # Full resumable multi-chunk 4K60 video upload flow
            part1 = b"\x00\x00\x00\x18ftypisom" + b"A" * 4096
            part2 = b"B" * 4096
            part3 = b"C" * 1024
            full_video = part1 + part2 + part3
            video_sha = hashlib.sha256(full_video).hexdigest()

            init_resp = client.post(
                "/api/mobile/uploads/init",
                headers=headers,
                json={
                    "filename": "VID_2026_4K60.mp4",
                    "total_bytes": len(full_video),
                    "sha256": video_sha.upper(),
                    "captured_at": "2026-07-04T20:30:00Z",
                },
            )
            assert init_resp.status_code == 200, init_resp.text
            sid = init_resp.json()["session_id"]
            assert init_resp.json()["status"] == "initialized"

            # Chunk 1 at offset 0
            p1 = client.patch(
                f"/api/mobile/uploads/{sid}",
                headers={**headers, "X-Upload-Offset": "0"},
                content=part1,
            )
            assert p1.status_code == 200
            assert p1.json()["received_bytes"] == len(part1)
            assert p1.json()["complete"] is False

            # Wrong offset rejected cleanly with 409 + X-Upload-Offset
            bad_off = client.patch(
                f"/api/mobile/uploads/{sid}",
                headers={**headers, "X-Upload-Offset": "0"},
                content=part2,
            )
            assert bad_off.status_code == 409
            assert bad_off.headers["x-upload-offset"] == str(len(part1))

            # Resume status query
            st = client.get(f"/api/mobile/uploads/{sid}")
            assert st.status_code == 200
            assert st.json()["received_bytes"] == len(part1)

            # Premature complete rejected with 400
            early = client.post(f"/api/mobile/uploads/{sid}/complete", headers=headers)
            assert early.status_code == 400

            # Chunk 2 & Chunk 3
            p2 = client.patch(
                f"/api/mobile/uploads/{sid}",
                headers={**headers, "X-Upload-Offset": str(len(part1))},
                content=part2,
            )
            assert p2.status_code == 200
            p3 = client.patch(
                f"/api/mobile/uploads/{sid}",
                headers={**headers, "Upload-Offset": str(len(part1) + len(part2))},
                content=part3,
            )
            assert p3.status_code == 200
            assert p3.json()["complete"] is True

            # Complete verifies SHA-256, commits file atomically, and enqueues scan_dir
            done = client.post(f"/api/mobile/uploads/{sid}/complete", headers=headers)
            assert done.status_code == 200, done.text
            assert done.json()["status"] == "uploaded"
            assert done.json()["sha256"] == video_sha
            final_file = inbox_dir / "VID_2026_4K60.mp4"
            assert final_file.is_file()
            assert final_file.read_bytes() == full_video

            # Staging artifacts cleaned up
            assert not (inbox_dir / ".mirrormere_uploads" / f"{sid}.part").exists()
            with db.read_conn() as rconn:
                scan_job = rconn.execute(
                    "SELECT status FROM jobs WHERE job_type = 'scan_dir' AND status = 'queued'"
                ).fetchone()
                assert scan_job is not None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_media_proxy_semaphore_video_proxy_and_motion_video_o_rdonly(
    tmp_path: Path,
) -> None:
    db, cfg = _make_db(tmp_path)
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir()

    # Seed 8 photos for concurrency Semaphore(4) test + 1 video proxy + 1 Android Motion Photo
    asset_ids: list[int] = []
    with db.write_tx() as conn:
        lib_id = _insert_lib(conn, lib_dir)
        for i in range(8):
            img_file = lib_dir / f"p_{i}.jpg"
            Image.new("RGB", (64, 64), (i * 25, 100, 180)).save(img_file, format="JPEG")
            asset_ids.append(_insert_asset(conn, lib_id, rel_path=f"p_{i}.jpg"))

        # Video proxy asset
        vid_proxy_bytes = b"\x00\x00\x00\x1cftypisom" + bytes(range(256)) * 4
        vid_asset_id = _insert_asset(
            conn,
            lib_id,
            rel_path="clip.mov",
            media_type="video",
            video_proxy_rel_path="01/vid_proxy.mp4",
        )
        vp_path = cfg.cache_dir / "video_proxies" / "01" / "vid_proxy.mp4"
        vp_path.parent.mkdir(parents=True, exist_ok=True)
        vp_path.write_bytes(vid_proxy_bytes)

        # Android Motion Photo (JPEG prefix + embedded MP4 trailer)
        jpeg_prefix = b"\xff\xd8\xff\xe0" + b"JPEG_BODY_DATA_" * 30 + b"\xff\xd9"
        mp4_trailer = b"\x00\x00\x00\x18ftypmp42" + b"MOTION_VIDEO_FRAME_" * 40
        motion_file = lib_dir / "PXL_20260701_MP.jpg"
        motion_file.write_bytes(jpeg_prefix + mp4_trailer)
        motion_asset_id = _insert_asset(
            conn,
            lib_id,
            rel_path="PXL_20260701_MP.jpg",
            motion_photo_offset=len(jpeg_prefix),
        )

    app = create_app(
        config=cfg,
        db=db,
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )

    # 1. Prove on-demand ensure_proxy is strictly capped by asyncio.Semaphore(4)
    active_count = 0
    peak_active = 0
    cnt_lock = threading.Lock()

    def _slow_ensure_proxy(db_arg: Database, cfg_arg: BootstrapConfig, aid: int, tier: str) -> Path:
        nonlocal active_count, peak_active
        with cnt_lock:
            active_count += 1
            peak_active = max(peak_active, active_count)
        try:
            time.sleep(0.06)
            out = cfg_arg.proxies_dir / tier / f"{aid % 256:02x}" / f"{aid}.webp"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"RIFF\x12\x00\x00\x00WEBPVP8 ")
            return out
        finally:
            with cnt_lock:
                active_count -= 1

    try:
        with patch("mirrormere.worker.handlers.proxies.ensure_proxy", side_effect=_slow_ensure_proxy):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 51003)),
                base_url="http://127.0.0.1:8742",
            ) as client:
                responses = await asyncio.gather(
                    *(client.get(f"/media/proxy/{aid}/micro_320") for aid in asset_ids)
                )
                assert all(r.status_code == 200 for r in responses)
                assert 1 <= peak_active <= 4, f"Expected <=4 concurrent ensure_proxy, got {peak_active}"

                # 2. GET/HEAD /media/video-proxy/{asset_id} with Range & private caching
                vh = await client.head(f"/media/video-proxy/{vid_asset_id}")
                assert vh.status_code == 200
                assert vh.content == b""
                assert vh.headers["content-length"] == str(len(vid_proxy_bytes))
                assert vh.headers["accept-ranges"] == "bytes"
                assert vh.headers["cache-control"] == "private, max-age=86400"

                vr = await client.get(
                    f"/media/video-proxy/{vid_asset_id}?v=2",
                    headers={"Range": "bytes=16-47"},
                )
                assert vr.status_code == 206
                assert vr.content == vid_proxy_bytes[16:48]
                assert vr.headers["content-range"] == f"bytes 16-47/{len(vid_proxy_bytes)}"
                assert vr.headers["cache-control"] == "private, max-age=31536000, immutable"

                # 3. GET/HEAD /media/motion-video/{asset_id} slices embedded MP4 strictly O_RDONLY
                open_flags_seen: list[int] = []
                real_os_open = os.open

                def _spy_open(path_arg: Any, flags: int, *a: Any, **kw: Any) -> int:
                    if str(path_arg).endswith("PXL_20260701_MP.jpg"):
                        open_flags_seen.append(flags)
                    return real_os_open(path_arg, flags, *a, **kw)

                with patch("mirrormere.api.routes.media.os.open", side_effect=_spy_open):
                    mh = await client.head(f"/media/motion-video/{motion_asset_id}")
                    assert mh.status_code == 200
                    assert mh.content == b""
                    assert mh.headers["content-type"] == "video/mp4"
                    assert mh.headers["content-length"] == str(len(mp4_trailer))
                    assert mh.headers["cache-control"] == "private, max-age=3600"

                    mg = await client.get(f"/media/motion-video/{motion_asset_id}")
                    assert mg.status_code == 200
                    assert mg.content == mp4_trailer

                    mr = await client.get(
                        f"/media/motion-video/{motion_asset_id}",
                        headers={"Range": "bytes=0-15"},
                    )
                    assert mr.status_code == 206
                    assert mr.content == mp4_trailer[:16]
                    assert mr.headers["content-range"] == f"bytes 0-15/{len(mp4_trailer)}"

                # 4. On-demand singleflight video proxy transcode when video_proxy_rel_path is NULL
                with db.write_tx() as conn:
                    conn.execute(
                        "UPDATE assets SET video_proxy_rel_path = NULL WHERE id = ?",
                        (vid_asset_id,),
                    )
                if vp_path.exists():
                    vp_path.unlink()

                gen_calls = 0

                def _fake_generate_video_proxy(
                    _db: Any, _cfg: Any, aid: int, *, fmt: str = "mp4"
                ) -> dict[str, Any]:
                    nonlocal gen_calls
                    gen_calls += 1
                    time.sleep(0.05)
                    ext = "webm" if fmt == "webm" else "mp4"
                    rel = f"{aid % 256:02x}/{aid}.{ext}"
                    out_file = _cfg.cache_dir / "video_proxies" / rel
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_bytes(vid_proxy_bytes)
                    with _db.write_tx() as wconn:
                        wconn.execute(
                            "UPDATE assets SET video_proxy_rel_path = ? WHERE id = ?",
                            (rel, aid),
                        )
                    return {"asset_id": aid, "video_proxy_rel_path": rel, "byte_size": len(vid_proxy_bytes)}

                with patch(
                    "mirrormere.worker.handlers.video_intel.generate_video_proxy",
                    side_effect=_fake_generate_video_proxy,
                ):
                    r1, r2, r3 = await asyncio.gather(
                        client.get(f"/media/video-proxy/{vid_asset_id}", headers={"Range": "bytes=0-15"}),
                        client.get(f"/media/video-proxy/{vid_asset_id}", headers={"Range": "bytes=16-31"}),
                        client.head(f"/media/video-proxy/{vid_asset_id}"),
                    )
                    assert gen_calls == 1, f"Expected singleflight transcode (1 call), got {gen_calls}"
                    assert r1.status_code == 206 and r1.content == vid_proxy_bytes[:16]
                    assert r2.status_code == 206 and r2.content == vid_proxy_bytes[16:32]
                    assert r3.status_code == 200 and r3.headers["content-length"] == str(len(vid_proxy_bytes))

                assert len(open_flags_seen) >= 3
                for fl in open_flags_seen:
                    assert (fl & (os.O_WRONLY | os.O_RDWR)) == 0, "motion-video MUST open strictly O_RDONLY"

                # Non-motion photo returns 404
                no_mp = await client.get(f"/media/motion-video/{asset_ids[0]}")
                assert no_mp.status_code == 404
    finally:
        db.close()
