"""Comprehensive tests for OKLab LUTs, tone curves, Auto-Develop, archival dates, Clean Up & safety."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.briefing_taste import _select_moment_diverse, get_darkroom_briefing
from mirrormere.db.queries.cleanup import (
    get_cleanup_summary,
    list_cleanup_items,
    mark_cleanup_keep,
    review_cleanup_again,
)
from mirrormere.models import AssetSummary, ParametricRecipe, RenderVersionRequest
from mirrormere.worker.handlers.auto_advisor import PhotoLight, suggest_recipe_from_rgb
from mirrormere.worker.handlers.bursts_dedup import recompute_duplicates_and_bursts
from mirrormere.worker.handlers.edit_renderer import (
    apply_parametric_recipe_fullres,
    inspect_in_place_replace_safety,
    render_and_save_version,
)
from mirrormere.worker.handlers.geo_tagger import apply_capture_date_to_assets
from mirrormere.worker.handlers.luts import apply_lut_to_rgb, list_available_luts
from mirrormere.worker.handlers.metadata import parse_normalized_metadata
from mirrormere.worker.handlers.proxies import compute_pixel_quality_from_bytes
from mirrormere.worker.handlers.scanner import (
    parse_date_with_precision_from_filename,
    parse_date_with_precision_from_folder,
)
from mirrormere.worker.supervisor import compute_adaptive_lane_targets


def _make_config(tmp_path: Path) -> BootstrapConfig:
    return BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )


def _setup_db(tmp_path: Path) -> tuple[BootstrapConfig, Database]:
    cfg = _make_config(tmp_path)
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    return cfg, db


def _jpeg_bytes(rgb: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _insert_lib_and_asset(
    db: Database,
    lib_root: Path,
    filename: str,
    rgb: np.ndarray | None = None,
    *,
    captured_at: str = "2024-06-15T10:00:00.000Z",
    date_precision: str = "time",
    date_origin: str = "camera",
    date_conflict_year: int | None = None,
    quality_issue: str | None = None,
    is_clutter: int = 0,
    rating: int = 0,
    flag: str = "none",
    phash_64: int | None = None,
    dhash_64: int | None = None,
) -> tuple[int, int, Path]:
    lib_root.mkdir(parents=True, exist_ok=True)
    path = lib_root / filename
    arr = rgb if rgb is not None else np.full((64, 64, 3), 120, dtype=np.uint8)
    path.write_bytes(_jpeg_bytes(arr))
    st = path.stat()

    with db.write_tx() as conn:
        lib_row = conn.execute(
            "SELECT id FROM libraries WHERE root_path = ?",
            (str(lib_root),),
        ).fetchone()
        if lib_row is None:
            cur = conn.execute(
                "INSERT INTO libraries (name, root_path, role) VALUES (?, ?, 'main')",
                ("TestLib", str(lib_root)),
            )
            lib_id = int(cur.lastrowid)
        else:
            lib_id = int(lib_row["id"])

        dt = datetime.fromisoformat(captured_at.replace("Z", "+00:00")).astimezone(UTC)
        cur = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns, inode,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                date_precision, date_origin, date_conflict_year,
                quality_issue, is_clutter_candidate, rating, flag,
                phash_64, dhash_64, status
            )
            VALUES (
                ?, ?, '', ?, ?, 'jpg',
                'photo', 'image/jpeg', ?, ?, ?,
                ?, ?, 1.0,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, 'active'
            )
            """,
            (
                lib_id,
                filename,
                filename,
                Path(filename).stem,
                int(st.st_size),
                int(st.st_mtime_ns),
                int(st.st_ino),
                int(arr.shape[1]),
                int(arr.shape[0]),
                captured_at,
                dt.year,
                dt.month,
                dt.day,
                date_precision,
                date_origin,
                date_conflict_year,
                quality_issue,
                is_clutter,
                rating,
                flag,
                phash_64,
                dhash_64,
            ),
        )
        asset_id = int(cur.lastrowid)
    return lib_id, asset_id, path


def test_oklab_luts_skin_guard_and_yellow_filter_bw() -> None:
    luts = list_available_luts(None)
    ids = {lut.id for lut in luts}
    assert {
        "film_portra_subtle",
        "film_classic_chrome",
        "film_trix_bw",
        "film_cinestill_night",
        "film_studio_natural",
        "film_gold_400",
        "film_nord_100",
        "film_fade_200",
    }.issubset(ids)

    # Yellow-filter monochrome brightens orange relative to blue of similar sRGB brightness
    patch = np.zeros((2, 2, 3), dtype=np.uint8)
    patch[0, 0] = [215, 130, 50]  # warm orange
    patch[0, 1] = [50, 130, 215]  # cool sky blue
    bw = apply_lut_to_rgb(patch, "film_trix_bw", strength=1.0)
    assert bw[0, 0, 0] == bw[0, 0, 1] == bw[0, 0, 2]
    assert int(bw[0, 0, 0]) > int(bw[0, 1, 0]) + 15

    # Skin tones stay restrained under strong Cine 800 grading compared to greens
    colors = np.zeros((2, 2, 3), dtype=np.uint8)
    colors[0, 0] = [210, 160, 132]  # warm skin midtone
    colors[0, 1] = [70, 165, 80]  # foliage green
    graded = apply_lut_to_rgb(colors, "film_cinestill_night", strength=1.0)
    skin_delta = float(np.linalg.norm(graded[0, 0].astype(float) - colors[0, 0].astype(float)))
    green_delta = float(np.linalg.norm(graded[0, 1].astype(float) - colors[0, 1].astype(float)))
    assert skin_delta < green_delta


def test_darkroom_tone_rolloff_endpoint_contrast_and_hdr_replace_guard(tmp_path: Path) -> None:
    # 1. Positive EV rolls off highlights smoothly instead of clipping bright tones to 255
    ramp = np.zeros((1, 2, 3), dtype=np.uint8)
    ramp[0, 0] = [190, 190, 190]
    ramp[0, 1] = [235, 235, 235]
    lifted = apply_parametric_recipe_fullres(ramp, ParametricRecipe(exposure_ev=0.8))
    assert int(lifted[0, 0, 0]) > 190
    assert int(lifted[0, 1, 0]) > int(lifted[0, 0, 0])
    assert int(lifted[0, 1, 0]) < 255  # Highlight shoulder retains separation

    # 2. Endpoint-anchored contrast keeps pure black at 0 and pure white at 255
    extremes = np.array([[[0, 0, 0], [128, 128, 128], [255, 255, 255]]], dtype=np.uint8)
    contrasted = apply_parametric_recipe_fullres(extremes, ParametricRecipe(contrast=60.0))
    assert tuple(int(c) for c in contrasted[0, 0]) == (0, 0, 0)
    assert tuple(int(c) for c in contrasted[0, 2]) == (255, 255, 255)

    # 3. Auxiliary-data guard blocks replace_original on HDR gain-map JPEGs
    cfg, db = _setup_db(tmp_path)
    lib_root = tmp_path / "photos"
    _, asset_id, jpg_path = _insert_lib_and_asset(db, lib_root, "ultrahdr.jpg")
    # Append an Ultra HDR gain map XMP marker inside the JPEG bytes
    raw = jpg_path.read_bytes()
    jpg_path.write_bytes(raw[:20] + b"hdrgm:GainMapMax=2.0" + raw[20:])

    reason = inspect_in_place_replace_safety(jpg_path)
    assert reason is not None and "HDR" in reason

    with pytest.raises(ValueError, match="HDR gain map"):
        render_and_save_version(
            db,
            cfg,
            asset_id,
            RenderVersionRequest(
                destination="replace_original",
                confirm_replace_original=True,
                format="jpeg",
            ),
        )


def test_local_auto_develop_advisor_closed_loop_and_locked_sliders(tmp_path: Path) -> None:
    # Dark underexposed photo should receive a positive exposure_ev and "More light" reason
    rng = np.random.default_rng(7)
    dark = rng.integers(15, 55, size=(120, 120, 3), dtype=np.uint8)
    recipe, reason, ranked, metrics = suggest_recipe_from_rgb(dark)
    assert recipe.exposure_ev >= 0.2
    assert reason == "More light"
    assert len(ranked) >= 4
    assert metrics["mean"] < 0.25

    # Blue sky photo should NOT trigger strong neutral white balance shift (non-neutral excluded)
    sky = np.full((64, 64, 3), [70, 145, 230], dtype=np.uint8)
    sky_light = PhotoLight.from_rgb_u8(sky)
    assert sky_light.neutral_cast == 0.0

    # Locked sliders must be preserved verbatim
    base = ParametricRecipe(exposure_ev=-0.35, lut_id="film_trix_bw")
    locked_recipe, _, _, _ = suggest_recipe_from_rgb(
        dark,
        current_recipe=base,
        locked_sliders=["exposure_ev", "lut_id"],
    )
    assert locked_recipe.exposure_ev == -0.35
    assert locked_recipe.lut_id == "film_trix_bw"

    # End-to-end REST endpoint test
    cfg, db = _setup_db(tmp_path)
    _, asset_id, _ = _insert_lib_and_asset(db, tmp_path / "lib", "dark.jpg", dark)
    app = create_app(config=cfg, db=db, enable_theme_watcher=False, probe_llama_in_status=False)
    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]
        resp = client.post(
            f"/api/assets/{asset_id}/auto-develop",
            headers={"X-Mirrormere-CSRF": csrf},
            json={"locked_sliders": ["contrast"], "current_recipe": {"contrast": 11.0}},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["asset_id"] == asset_id
        assert data["recipe"]["contrast"] == 11.0
        assert data["recipe"]["exposure_ev"] >= 0.2
        assert data["reason"] == "More light"


def test_archival_capture_dates_conflicts_burst_guard_and_batch_shift(tmp_path: Path) -> None:
    # Leading-year scan vs IMG_1995 serial
    scan_dt = parse_date_with_precision_from_filename("1995 Holiday 3.jpg")
    assert scan_dt is not None and scan_dt[0].year == 1995 and scan_dt[1] == "year"
    assert parse_date_with_precision_from_filename("IMG_1995.jpg") is None

    # Folder parsing: YYYY-MM, standalone year, and skipping multi-year ranges
    f_month = parse_date_with_precision_from_folder("Archive/2004-08 Summer")
    assert f_month is not None and f_month[0].year == 2004 and f_month[0].month == 8 and f_month[1] == "month"
    assert parse_date_with_precision_from_folder("1995-2000 Childhood") is None

    # Archival scan overrides conflicting modern scanner EXIF and records conflict year
    norm = parse_normalized_metadata(
        {"ExifIFD:DateTimeOriginal": "2024:03:10 14:20:00"},
        filename="1995 Holiday 3.jpg",
        mtime_ns=int(datetime(2024, 3, 10, tzinfo=UTC).timestamp() * 1e9),
        dir_path="Scans/1995",
    )
    assert norm["captured_year"] == 1995
    assert norm["date_precision"] == "year"
    assert norm["date_origin"] == "filename"
    assert norm["date_conflict_year"] == 2024

    # Burst guard: mtime-only photos 1 second apart must NOT form a temporal burst
    cfg, db = _setup_db(tmp_path)
    lib_root = tmp_path / "burst_lib"
    lib_id, a1, _ = _insert_lib_and_asset(
        db,
        lib_root,
        "scan1.jpg",
        captured_at="2024-02-29T10:00:00.000Z",
        date_origin="mtime",
        date_precision="day",
        phash_64=100,
        dhash_64=100,
    )
    _, a2, _ = _insert_lib_and_asset(
        db,
        lib_root,
        "scan2.jpg",
        captured_at="2024-02-29T10:00:01.000Z",
        date_origin="mtime",
        date_precision="day",
        phash_64=100,
        dhash_64=100,
    )
    summary = recompute_duplicates_and_bursts(db, library_id=lib_id)
    assert summary["burst_groups"] == 0

    # Batch shift: +1 year on Feb 29, 2024 safely clamps to Feb 28, 2025 and preserves relative 1s offset
    res = apply_capture_date_to_assets(
        db,
        asset_ids=[a1, a2],
        mode="shift",
        shift_amount=1,
        shift_unit="years",
        write_exif=False,
        sync_file_mtime=False,
    )
    assert res["updated_count"] == 2
    with db.read_conn() as conn:
        rows = conn.execute(
            "SELECT id, captured_at_utc, date_origin, date_conflict_year FROM assets WHERE id IN (?, ?) ORDER BY id",
            (a1, a2),
        ).fetchall()
    assert rows[0]["captured_at_utc"].startswith("2025-02-28T10:00:00")
    assert rows[1]["captured_at_utc"].startswith("2025-02-28T10:00:01")
    assert rows[0]["date_origin"] == "manual"
    assert rows[0]["date_conflict_year"] is None


def test_cleanup_hub_pixel_quality_keep_review_again_and_moment_diversity(tmp_path: Path) -> None:
    # Deterministic pixel quality detection
    black_img = _jpeg_bytes(np.full((64, 64, 3), 5, dtype=np.uint8))
    white_img = _jpeg_bytes(np.full((64, 64, 3), 250, dtype=np.uint8))
    flat_img = _jpeg_bytes(np.full((64, 64, 3), 120, dtype=np.uint8))
    assert compute_pixel_quality_from_bytes(black_img, sharpness_score=50.0)["quality_issue"] == "too_dark"
    assert compute_pixel_quality_from_bytes(white_img, sharpness_score=50.0)["quality_issue"] == "too_bright"
    assert compute_pixel_quality_from_bytes(flat_img, sharpness_score=2.0)["quality_issue"] == "blurry"
    assert compute_pixel_quality_from_bytes(flat_img, sharpness_score=50.0)["quality_issue"] == "low_contrast"

    cfg, db = _setup_db(tmp_path)
    lib_root = tmp_path / "cleanup_lib"
    # Asset matching BOTH quality_issue and clutter should only count ONCE in total_candidates
    _, a_both, _ = _insert_lib_and_asset(
        db,
        lib_root,
        "Screenshot_2025.jpg",
        quality_issue="too_dark",
        is_clutter=1,
    )
    _, a_conflict, _ = _insert_lib_and_asset(
        db,
        lib_root,
        "1998_scan.jpg",
        date_conflict_year=2024,
    )
    # Starred favorite must be excluded from quality cleanup
    _insert_lib_and_asset(db, lib_root, "fav_dark.jpg", quality_issue="too_dark", rating=4)

    with db.read_conn() as conn:
        s1 = get_cleanup_summary(conn)
        assert s1.quality_count == 1
        assert s1.clutter_count == 1
        assert s1.date_conflict_count == 1
        assert s1.total_candidates == 2  # deduplicated (a_both + a_conflict)

    # Keep hides without setting flag='pick' or rating>0
    with db.write_tx() as conn:
        keep_res = mark_cleanup_keep(conn, [a_both])
        assert keep_res.updated_count == 1
        assert keep_res.dismissed_count == 1
    with db.read_conn() as conn:
        row = conn.execute("SELECT rating, flag, cleanup_dismissed FROM assets WHERE id = ?", (a_both,)).fetchone()
        assert int(row["rating"]) == 0 and str(row["flag"]) == "none" and int(row["cleanup_dismissed"]) == 1
        s2 = get_cleanup_summary(conn)
        assert s2.total_candidates == 1
        dismissed_list = list_cleanup_items(conn, category="dismissed")
        assert [i.asset.id for i in dismissed_list.items] == [a_both]

    # Review again restores
    with db.write_tx() as conn:
        rev = review_cleanup_again(conn)
        assert rev.updated_count == 1
        assert rev.dismissed_count == 0
    with db.read_conn() as conn:
        assert get_cleanup_summary(conn).total_candidates == 2
        briefing = get_darkroom_briefing(conn)
        assert briefing.cleanup_candidate_count == 2

    # Moment-diverse briefing selection spreads across 5-minute windows
    def _dummy(aid: int, ts: str) -> AssetSummary:
        return AssetSummary(
            id=aid,
            library_id=1,
            rel_path=f"{aid}.jpg",
            filename=f"{aid}.jpg",
            media_type="photo",
            captured_at=ts,
            micro_url=f"/m/{aid}",
            grid_url=f"/g/{aid}",
        )

    picks = [
        _dummy(1, "2025-05-01T12:00:00Z"),
        _dummy(2, "2025-05-01T12:01:00Z"),  # same 5-min bin as #1
        _dummy(3, "2025-05-01T12:15:00Z"),  # distinct bin
        _dummy(4, "2025-05-01T12:30:00Z"),  # distinct bin
    ]
    diverse = _select_moment_diverse(picks, limit=3, bin_seconds=300)
    assert [p.id for p in diverse] == [1, 3, 4]


def test_pre_trash_survivor_verification_and_viewer_throttling(tmp_path: Path) -> None:
    cfg, db = _setup_db(tmp_path)
    lib_root = tmp_path / "safe_lib"
    _, target_id, target_path = _insert_lib_and_asset(db, lib_root, "dup_copy.jpg")
    _, survivor_id, survivor_path = _insert_lib_and_asset(db, lib_root, "dup_orig.jpg")

    app = create_app(config=cfg, db=db, enable_theme_watcher=False, probe_llama_in_status=False)
    app.state.asset_trash_dir = tmp_path / "trash"

    with TestClient(app) as client:
        csrf = client.get("/api/bootstrap").json()["csrf_token"]
        headers = {"X-Mirrormere-CSRF": csrf}

        # 1. Overlapping survivor must fail with 409 and leave target untouched
        r_overlap = client.post(
            f"/api/assets/{target_id}/delete",
            headers=headers,
            json={"confirm": True, "survivor_asset_ids": [target_id]},
        )
        assert r_overlap.status_code == 409
        assert target_path.exists()

        # 2. Modified survivor on disk must abort deletion with 409
        orig_bytes = survivor_path.read_bytes()
        survivor_path.write_bytes(orig_bytes + b"tampered")
        r_modified = client.post(
            f"/api/assets/{target_id}/delete",
            headers=headers,
            json={"confirm": True, "survivor_asset_ids": [survivor_id]},
        )
        assert r_modified.status_code == 409
        assert target_path.exists()

        # 3. Restore survivor bytes + mtime -> delete succeeds safely
        survivor_path.write_bytes(orig_bytes)
        with db.read_conn() as conn:
            srow = conn.execute("SELECT mtime_ns FROM assets WHERE id = ?", (survivor_id,)).fetchone()
        import os

        ns = int(srow["mtime_ns"])
        os.utime(survivor_path, ns=(ns, ns))
        r_ok = client.post(
            f"/api/assets/{target_id}/delete",
            headers=headers,
            json={"confirm": True, "survivor_asset_ids": [survivor_id]},
        )
        assert r_ok.status_code == 200
        assert not target_path.exists()
        assert survivor_path.exists()

        # 4. Viewer activity endpoint + adaptive target throttling
        r_va = client.post("/api/pipeline/viewer-activity?active=true&ttl_seconds=30", headers=headers)
        assert r_va.status_code == 200
        assert r_va.json()["active"] is True

    throttled = compute_adaptive_lane_targets(
        lanes=("ingest_fast", "thumbs", "face_cpu", "visual_embed_cpu", "ocr_cpu"),
        baseline_concurrencies={"ingest_fast": 1, "thumbs": 4, "face_cpu": 3, "visual_embed_cpu": 3, "ocr_cpu": 2},
        lane_states={k: "running" for k in ("ingest_fast", "thumbs", "face_cpu", "visual_embed_cpu", "ocr_cpu")},
        lane_activity={"face_cpu": (50, 1), "visual_embed_cpu": (50, 1)},
        on_ac_power=True,
        performance_profile="auto",
        viewer_active=True,
        cpu_count=16,
    )
    assert throttled["face_cpu"] == 1
    assert throttled["visual_embed_cpu"] == 1
    assert throttled["ocr_cpu"] == 1
