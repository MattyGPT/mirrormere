"""Comprehensive tests for Mirrormere SQLite schema, migrations, sqlite-vec, queries, jobs, and GeoNames."""

from __future__ import annotations

import sqlite3
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from mirrormere.config import get_migrations_dir, get_repo_root
from mirrormere.db.connection import Database, open_write_connection
from mirrormere.db.geonames import get_geonames_status, reverse_geocode
from mirrormere.db.migrator import MigrationChecksumError, apply_migrations
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import AssetUpdateRequest, LibraryCreate, VlmPhotoAnalysis


def _make_db(tmp_path: Path) -> Database:
    db_path = tmp_path / "catalog.db"
    db = Database(db_path)
    res = db.migrate()
    assert res.applied_versions == [1]
    assert res.current_version == 1
    return db


def _insert_sample_asset(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    rel_path: str,
    captured_at_utc: str,
    year: int,
    month: int,
    day: int,
    media_type: str = "photo",
    rating: int = 0,
    flag: str = "none",
    primary_asset_id: int | None = None,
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
            rating, flag, primary_asset_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 102400, 1700000000000000000,
                4000, 3000, 1.3333, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            library_id,
            rel_path,
            dir_path,
            filename,
            stem,
            ext.lower(),
            media_type,
            "image/jpeg" if media_type == "photo" else "video/quicktime",
            captured_at_utc,
            year,
            month,
            day,
            rating,
            flag,
            primary_asset_id,
        ),
    )
    asset_id = int(cur.fetchone()["id"])
    assets_q.sync_asset_search_doc(conn, asset_id)
    return asset_id


def test_migration_idempotency_backup_and_checksum(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.db"
    migs_dir = tmp_path / "migrations"
    migs_dir.mkdir()
    orig_sql = (get_migrations_dir() / "0001_initial_schema.sql").read_text(encoding="utf-8")
    mig1 = migs_dir / "0001_initial_schema.sql"
    mig1.write_text(orig_sql, encoding="utf-8")

    conn = open_write_connection(db_path)
    try:
        # First run applies v1 without needing backup
        r1 = apply_migrations(conn, migrations_dir=migs_dir)
        assert r1.applied_versions == [1]
        assert r1.current_version == 1
        assert r1.backup_path is None

        # Second run is a clean no-op
        r2 = apply_migrations(conn, migrations_dir=migs_dir)
        assert r2.applied_versions == []
        assert r2.current_version == 1
        assert r2.backup_path is None

        # Verify WAL & foreign_keys pragmas
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

        # Add a second migration and verify VACUUM INTO backup is automatically created
        mig2 = migs_dir / "0002_test_noop.sql"
        mig2.write_text(
            "INSERT OR IGNORE INTO app_settings (key, value_json) VALUES ('test_mig2', 'ok');\n",
            encoding="utf-8",
        )
        r3 = apply_migrations(conn, migrations_dir=migs_dir, backups_dir=tmp_path / "backups")
        assert r3.applied_versions == [2]
        assert r3.current_version == 2
        assert r3.backup_path is not None
        assert r3.backup_path.is_file()
        assert settings_q.get_setting(conn, "test_mig2") == "ok"

        # Tampering with an already-applied migration raises MigrationChecksumError
        mig1.write_text(orig_sql + "\n-- tampered\n", encoding="utf-8")
        with pytest.raises(MigrationChecksumError):
            apply_migrations(conn, migrations_dir=migs_dir)
    finally:
        conn.close()


def test_sqlite_vec_between_query_on_vec_text_embeddings(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            vec_ver = conn.execute("SELECT vec_version()").fetchone()[0]
            assert vec_ver.startswith("v")

            def _pack_vec(primary_idx: int) -> bytes:
                vals = [0.0] * 384
                vals[primary_idx] = 1.0
                return struct.pack("384f", *vals)

            conn.execute(
                """
                INSERT INTO vec_text_embeddings (
                    asset_id, embedding, library_id, captured_year, media_type, model_config_id
                )
                VALUES (?, ?, 1, 2019, 'photo', 1),
                       (?, ?, 1, 2023, 'photo', 1),
                       (?, ?, 1, 2025, 'photo', 1)
                """,
                (101, _pack_vec(0), 102, _pack_vec(0), 103, _pack_vec(1)),
            )

        with db.read_conn() as conn:
            query_vec = struct.pack("384f", *([1.0] + [0.0] * 383))
            rows = conn.execute(
                """
                SELECT asset_id, distance
                FROM vec_text_embeddings
                WHERE embedding MATCH ?
                  AND k = 10
                  AND media_type = 'photo'
                  AND captured_year BETWEEN 2020 AND 2026
                ORDER BY distance ASC
                """,
                (query_vec,),
            ).fetchall()
            # 2019 row excluded by BETWEEN; 2023 matches closest (distance ~0.0)
            asset_ids = [int(r["asset_id"]) for r in rows]
            assert 101 not in asset_ids
            assert asset_ids[0] == 102
            assert rows[0]["distance"] == pytest.approx(0.0, abs=1e-5)
    finally:
        db.close()


def test_seeded_defaults_and_settings_atomic_patch(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    try:
        with db.read_conn() as conn:
            all_cfg = settings_q.get_all_settings(conn)
            assert all_cfg["offline_mode"] == "false"
            assert all_cfg["settings_version"] == "1"
            assert all_cfg["xmp_export_mode"] == "export_bundle"
            assert all_cfg["geonames_enrich_landmarks"] == "true"
            assert all_cfg["vlm_backfill_policy"] == "prefer_loaded_vision"
            assert all_cfg["vlm_allow_model_swap"] == "false"
            assert all_cfg["cloud_model_default"] == "gemini-4-neon"
            assert all_cfg["cloud_model_cleanup"] == "gemini-nano-banana-3"
            assert settings_q.get_settings_version(conn) == 1

        with db.write_tx() as conn:
            new_ver, updated = settings_q.patch_settings(
                conn,
                {
                    "offline_mode": "true",
                    "vlm_allow_model_swap": "true",
                    "settings_version": "999",  # reserved key must be ignored
                },
            )
            assert new_ver == 2
            assert updated["settings_version"] == "2"
            assert updated["offline_mode"] == "true"
            assert updated["vlm_allow_model_swap"] == "true"

            # Flipping offline_mode='true' automatically pauses cloud_optin lane
            cloud_state = conn.execute(
                "SELECT state FROM pipeline_lanes WHERE lane = 'cloud_optin'"
            ).fetchone()["state"]
            assert cloud_state == "paused_offline"

        with db.write_tx() as conn:
            new_ver, _ = settings_q.patch_settings(conn, {"offline_mode": "false"})
            assert new_ver == 3
            cloud_state = conn.execute(
                "SELECT state FROM pipeline_lanes WHERE lane = 'cloud_optin'"
            ).fetchone()["state"]
            assert cloud_state == "running"
    finally:
        db.close()


def test_keyset_pagination_detail_update_and_fts_sync(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            lib = libs_q.create_library(
                conn, LibraryCreate(name="Main", root_path=str(tmp_path / "photos"))
            )
            assert lib.is_available is True
            assert libs_q.set_library_available(conn, lib.id, False) is True
            assert libs_q.get_library(conn, lib.id).is_available is False  # type: ignore[union-attr]
            assert libs_q.set_library_available(conn, lib.id, True) is True

            ids: list[int] = []
            # Insert 5 photos including two with identical captured_at_utc to test tie-breaker
            timestamps = [
                ("2024/01/IMG_001.jpg", "2024-01-10T10:00:00.000Z", 2024, 1, 10),
                ("2024/01/IMG_002.jpg", "2024-01-15T12:00:00.000Z", 2024, 1, 15),
                ("2024/02/IMG_003.jpg", "2024-02-01T08:00:00.000Z", 2024, 2, 1),
                ("2024/02/IMG_004.jpg", "2024-02-01T08:00:00.000Z", 2024, 2, 1),
                ("2025/06/IMG_005.jpg", "2025-06-20T19:30:00.000Z", 2025, 6, 20),
            ]
            for rel, ts, y, m, d in timestamps:
                ids.append(
                    _insert_sample_asset(
                        conn, lib.id, rel_path=rel, captured_at_utc=ts, year=y, month=m, day=d
                    )
                )

            # Attach Live Photo companion to IMG_005 (should be stacked, not top-level)
            live_mov_id = _insert_sample_asset(
                conn,
                lib.id,
                rel_path="2025/06/IMG_005.mov",
                captured_at_utc="2025-06-20T19:30:00.000Z",
                year=2025,
                month=6,
                day=20,
                media_type="live_photo_motion",
                primary_asset_id=ids[4],
            )
            conn.execute(
                """
                INSERT INTO asset_pairs (primary_asset_id, secondary_asset_id, pair_type)
                VALUES (?, ?, 'live_photo')
                """,
                (ids[4], live_mov_id),
            )

            # Attach metadata, location, and VLM annotation to IMG_005
            conn.execute(
                """
                INSERT INTO asset_metadata (
                    asset_id, camera_make, camera_model, lens_model,
                    focal_length_mm, aperture_fnumber, shutter_display, iso,
                    gps_lat, gps_lon, date_source, raw_exif_json, extractor_version
                )
                VALUES (?, 'Sony', 'ILCE-7M4', 'FE 35mm F1.4 GM',
                        35.0, 1.4, '1/1000', 100, 35.6595, 139.7004,
                        'exif_original', '{}', 'exiftool-13.55')
                """,
                (ids[4],),
            )
            conn.execute(
                """
                INSERT INTO asset_locations (
                    asset_id, country_code, country_name, admin1_name, city_name,
                    neighborhood_or_landmark, display_path, source, confidence
                )
                VALUES (?, 'JP', 'Japan', 'Tokyo', 'Tokyo', 'Shibuya',
                        'Japan > Tokyo > Shibuya', 'exif_gps', 1.0)
                """,
                (ids[4],),
            )
            mc_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_model_configs (provider, model_id, task_type)
                    VALUES ('llama_server', 'qwen/qwen4-35b-a3b', 'vlm_tag')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            conn.execute(
                """
                INSERT INTO vlm_annotations (
                    asset_id, model_config_id, is_active, scene_summary,
                    tags_json, subjects_json, setting, lighting, mood_json,
                    dominant_colors_json, quality_sharpness, quality_exposure,
                    quality_framing, aesthetic_tier, raw_response_json
                )
                VALUES (?, ?, 1, 'Neon crossing in Shibuya at dusk',
                        '["neon","street","tokyo"]', '["pedestrians"]',
                        'outdoor', 'blue_hour', '["vibrant"]', '["#1E2A38","#FF4D6D"]',
                        'sharp', 'balanced', 'strong', 5, '{}')
                """,
                (ids[4], mc_id),
            )
            assets_q.sync_asset_search_doc(conn, ids[4])

        # Keyset pagination in pages of 2 -> must visit all 5 top-level assets in strict order
        seen: list[int] = []
        cursor: str | None = None
        with db.read_conn() as conn:
            while True:
                page = assets_q.list_assets(conn, cursor=cursor, limit=2)
                assert page.total_count == 5
                seen.extend(item.id for item in page.items)
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor

            assert seen == [ids[4], ids[3], ids[2], ids[1], ids[0]]

            buckets = assets_q.get_timeline_buckets(conn)
            assert [(b.year, b.month, b.count) for b in buckets] == [
                (2025, 6, 1),
                (2024, 2, 2),
                (2024, 1, 2),
            ]

            detail = assets_q.get_asset_detail(conn, ids[4])
            assert detail is not None
            assert detail.has_live_photo is True
            assert detail.live_video_url == f"/media/original/{live_mov_id}"
            assert detail.metadata is not None and detail.metadata.camera_model == "ILCE-7M4"
            assert detail.location is not None and detail.location.locality == "Shibuya"
            assert detail.vlm is not None and detail.vlm.model_id == "qwen/qwen4-35b-a3b"
            assert detail.blurhash_or_color == "#1E2A38"

        # Update rating, flag, and user_caption -> FTS5 search finds the new caption immediately
        with db.write_tx() as conn:
            updated = assets_q.update_asset(
                conn,
                ids[4],
                AssetUpdateRequest(rating=5, flag="pick", user_caption="Rainy lantern walk"),
            )
            assert updated is not None
            assert updated.rating == 5
            assert updated.flag == "pick"
            assert updated.user_caption == "Rainy lantern walk"

        with db.read_conn() as conn:
            hits = assets_q.list_assets(conn, q="lantern", min_rating=4, flag="pick", country="JP")
            assert [item.id for item in hits.items] == [ids[4]]
    finally:
        db.close()


def test_jobs_guardrails_ledger_immutability_and_circuit_breaker(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    try:
        with db.write_tx() as conn:
            # 1. Hard DB CHECK: cloud_optin job WITHOUT approval_id MUST fail
            with pytest.raises(sqlite3.IntegrityError):
                jobs_q.enqueue_job(
                    conn,
                    lane="cloud_optin",
                    job_type="cloud_edit_propose",
                    dedupe_key="cloud:no_approval",
                    approval_id=None,
                )

            # 2. Append-only trigger on ai_usage_ledger
            ap_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_approvals (
                        scope_type, operation_type, model_id, asset_count,
                        asset_ids_json, estimated_cost_usd, max_budget_usd, status
                    )
                    VALUES ('asset', 'cloud_edit_propose', 'gemini-4-neon', 1,
                            '[1]', 0.01, 0.05, 'approved')
                    RETURNING id
                    """
                ).fetchone()["id"]
            )
            ledger_id = int(
                conn.execute(
                    """
                    INSERT INTO ai_usage_ledger (
                        approval_id, provider, model_id, operation_type,
                        estimated_cost_usd, status
                    )
                    VALUES (?, 'gemini', 'gemini-4-neon', 'cloud_edit_propose', 0.01, 'succeeded')
                    RETURNING id
                    """,
                    (ap_id,),
                ).fetchone()["id"]
            )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(
                    "UPDATE ai_usage_ledger SET status = 'failed' WHERE id = ?", (ledger_id,)
                )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute("DELETE FROM ai_usage_ledger WHERE id = ?", (ledger_id,))

            # 3. Enqueue dedupe_key idempotency
            j1, created1 = jobs_q.enqueue_job(
                conn, lane="vlm_local", job_type="vlm_tag", dedupe_key="vlm:asset_1"
            )
            j1_dup, created_dup = jobs_q.enqueue_job(
                conn, lane="vlm_local", job_type="vlm_tag", dedupe_key="vlm:asset_1"
            )
            assert created1 is True
            assert created_dup is False
            assert j1 == j1_dup

            j2, created2 = jobs_q.enqueue_job(
                conn, lane="vlm_local", job_type="vlm_tag", dedupe_key="vlm:asset_2"
            )
            assert created2 is True and j2 != j1

            # 4. LLAMA_BUSY & LLAMA_OFFLINE never burn attempts; 3 LLAMA_OFFLINE trip circuit breaker
            t = 1_000_000
            claimed = jobs_q.claim_job(conn, lane="vlm_local", worker_id="w1", now_ms=t)
            assert claimed is not None and claimed["id"] == j1
            assert claimed["attempts"] == 1
            res_busy = jobs_q.fail_job(
                conn,
                job_id=j1,
                error_code="LLAMA_BUSY",
                error_message="slot busy",
                now_ms=t,
                retry_delay_ms=100,
            )
            assert res_busy["attempts"] == 0
            assert res_busy["status"] == "queued"

            # Trip circuit breaker via 3 consecutive LLAMA_OFFLINE failures
            for i in range(3):
                t += 500
                job = jobs_q.claim_job(conn, lane="vlm_local", worker_id="w1", now_ms=t)
                assert job is not None
                res_off = jobs_q.fail_job(
                    conn,
                    job_id=job["id"],
                    error_code="LLAMA_OFFLINE",
                    error_message="connection refused",
                    now_ms=t,
                    retry_delay_ms=100,
                    circuit_threshold=3,
                    circuit_base_backoff_ms=10_000,
                )
                assert res_off["attempts"] == 0
                if i < 2:
                    assert res_off["circuit_state"] == "closed"
                else:
                    assert res_off["circuit_state"] == "open"

            # While circuit is open and backoff hasn't expired, nobody can claim
            assert jobs_q.claim_job(conn, lane="vlm_local", worker_id="w1", now_ms=t + 1000) is None

            # Once backoff expires: single-flight canary claim wins for w1, blocks w2!
            t_probe = t + 15_000
            canary = jobs_q.claim_job(conn, lane="vlm_local", worker_id="w1", now_ms=t_probe)
            assert canary is not None
            assert canary["is_canary"] is True
            assert canary["attempts"] == 0  # canary does not burn attempts

            # Second concurrent worker MUST NOT get a second canary job
            assert jobs_q.claim_job(conn, lane="vlm_local", worker_id="w2", now_ms=t_probe) is None

            # Heartbeat & complete canary -> closes circuit breaker automatically!
            assert jobs_q.heartbeat_job(conn, job_id=canary["id"], worker_id="w1", now_ms=t_probe)
            assert jobs_q.complete_job(conn, job_id=canary["id"], worker_id="w1") is True

            lane_row = conn.execute(
                "SELECT state, circuit_state, consecutive_failures FROM pipeline_lanes WHERE lane = 'vlm_local'"
            ).fetchone()
            assert lane_row["state"] == "running"
            assert lane_row["circuit_state"] == "closed"
            assert lane_row["consecutive_failures"] == 0

            # 5. Stale lease reaper reclaims expired job
            j_lease = jobs_q.claim_job(
                conn, lane="vlm_local", worker_id="w_dead", lease_ttl_ms=5000, now_ms=t_probe + 100
            )
            assert j_lease is not None
            reaped = jobs_q.reap_stale_leases(conn, now_ms=t_probe + 10_000)
            assert reaped == 1

            # 6. Pipeline status summary
            status = jobs_q.get_pipeline_status(conn)
            assert len(status.lanes) == 6
            assert status.counts.succeeded == 1
            assert status.counts.queued == 1

            # 7. Cloud lane defense-in-depth: offline_mode='true' blocks claim even with approval
            cloud_jid, cloud_created = jobs_q.enqueue_job(
                conn,
                lane="cloud_optin",
                job_type="cloud_edit_propose",
                dedupe_key="cloud:approved_1",
                approval_id=ap_id,
            )
            assert cloud_created is True
            settings_q.patch_settings(conn, {"offline_mode": "true"})
            assert (
                jobs_q.claim_job(conn, lane="cloud_optin", worker_id="cw1", now_ms=t_probe + 20_000)
                is None
            )
            settings_q.patch_settings(conn, {"offline_mode": "false"})
            claimed_cloud = jobs_q.claim_job(
                conn, lane="cloud_optin", worker_id="cw1", now_ms=t_probe + 20_000
            )
            assert claimed_cloud is not None and claimed_cloud["id"] == cloud_jid
    finally:
        db.close()


def test_vlm_photo_analysis_contract() -> None:
    sample = {
        "scene_summary": "Golden hour view of alpine ridge.",
        "tags": ["mountains", "golden hour", "landscape"],
        "subjects": ["mountain ridge"],
        "setting": "outdoor",
        "lighting": "golden_hour",
        "mood": ["serene"],
        "dominant_colors": ["#D97B48", "#1E2A38"],
        "quality": {
            "sharpness": "sharp",
            "exposure": "balanced",
            "framing": "strong",
            "is_screenshot_or_doc": False,
            "aesthetic_tier": 5,
        },
        "ocr_text": None,
        "inferred_location": None,
    }
    parsed = VlmPhotoAnalysis.model_validate(sample)
    assert parsed.quality.aesthetic_tier == 5
    fmt = VlmPhotoAnalysis.response_format_for_llama()
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "photo_analysis_v1"
    assert fmt["json_schema"]["strict"] is True


def test_build_geonames_from_local_dir_and_cos_lat_lookup(tmp_path: Path) -> None:
    fixtures = tmp_path / "geonames_fixtures"
    fixtures.mkdir()

    # countryInfo.txt (minimal GeoNames format: 19 columns)
    (fixtures / "countryInfo.txt").write_text(
        "#ISO\tISO3\tISO-Numeric\tfips\tCountry\tCapital\tArea\tPop\tContinent\n"
        "NO\tNOR\t578\tNO\tNorway\tOslo\t324220\t5400000\tEU\n"
        "JP\tJPN\t392\tJA\tJapan\tTokyo\t377835\t125000000\tAS\n",
        encoding="utf-8",
    )
    (fixtures / "admin1CodesASCII.txt").write_text(
        "NO.54\tTroms og Finnmark\tTroms og Finnmark\t12110599\n"
        "JP.40\tTokyo\tTokyo\t1850144\n",
        encoding="utf-8",
    )
    (fixtures / "admin2Codes.txt").write_text(
        "NO.54.5401\tTromsø\tTromso\t6453316\n",
        encoding="utf-8",
    )

    def _gn_row(
        gid: int,
        name: str,
        lat: float,
        lon: float,
        fclass: str,
        fcode: str,
        cc: str,
        a1: str,
        a2: str,
        pop: int,
    ) -> str:
        cols = [
            str(gid),
            name,
            name,
            "",
            f"{lat:.6f}",
            f"{lon:.6f}",
            fclass,
            fcode,
            cc,
            "",
            a1,
            a2,
            "",
            "",
            str(pop),
            "",
            "",
            "UTC",
            "2026-01-01",
        ]
        return "\t".join(cols)

    # High-latitude Tromso (69.65 N, cos(lat) ~= 0.348 -> 0.10 deg lon is only ~3.8 km!)
    # and Tokyo (35.69 N)
    (fixtures / "cities500.txt").write_text(
        "\n".join(
            [
                _gn_row(3133895, "Tromso", 69.6492, 18.9553, "P", "PPLA", "NO", "54", "5401", 75000),
                _gn_row(1850147, "Tokyo", 35.6895, 139.6917, "P", "PPLC", "JP", "40", "", 9700000),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Landmark enrichment file (JP.txt with Meiji Shrine + Shibuya PPLX + ignored utility row)
    (fixtures / "JP.txt").write_text(
        "\n".join(
            [
                _gn_row(1852586, "Shibuya", 35.6595, 139.7004, "P", "PPLX", "JP", "40", "", 230000),
                _gn_row(
                    6945979,
                    "Meiji Shrine",
                    35.6764,
                    139.6993,
                    "S",
                    "SHRN",
                    "JP",
                    "40",
                    "",
                    0,
                ),
                _gn_row(9999999, "Random Shed", 35.6765, 139.6994, "S", "BLDG", "JP", "40", "", 0),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    out_db = tmp_path / "reference" / "geonames.db"
    script = get_repo_root() / "scripts" / "build-geonames.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--from-local-dir",
            str(fixtures),
            "--landmark-countries",
            "JP,NO",
            "--output",
            str(out_db),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "has_landmarks=True" in proc.stdout

    status = get_geonames_status(out_db)
    assert status.installed is True
    assert status.has_landmarks is True
    # 2 cities + 2 kept landmarks/neighborhoods (BLDG filtered out)
    assert status.place_count == 4

    conn = sqlite3.connect(f"file:{out_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # High-latitude cos(lat) check: point 0.11 deg east of Tromso (~4.2 km).
        # Without cos(lat) scaling, initial +/-0.05 deg lon bbox would miss it!
        match_north = reverse_geocode(conn, 69.6492, 19.0653)
        assert match_north is not None
        assert match_north.country_code == "NO"
        assert match_north.city_name == "Tromso"
        assert match_north.distance_km < 5.0

        # Landmark lookup within 2 km of Meiji Shrine
        match_tokyo = reverse_geocode(conn, 35.6760, 139.6990)
        assert match_tokyo is not None
        assert match_tokyo.country_name == "Japan"
        assert match_tokyo.city_name == "Tokyo"
        assert match_tokyo.neighborhood_or_landmark == "Meiji Shrine"
        assert match_tokyo.display_path == "Japan > Tokyo > Meiji Shrine"
    finally:
        conn.close()
