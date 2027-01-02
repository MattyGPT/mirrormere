"""Comprehensive tests for Printable Photo Calendars, Holiday/Liturgical Engine, 300-DPI Export,
Prompt-Driven AI Print Curator (Local & Cloud), and 250-candidate `cloud_book_curate` cap.
"""

from __future__ import annotations

import io
import json
import os
import re
import stat
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.routes import calendars as calendars_route
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import books as books_q
from mirrormere.db.queries import calendars as cal_q
from mirrormere.db.queries import collections as col_q
from mirrormere.db.queries import edits_cloud as ec_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import (
    CloudApproveRequest,
    CloudEstimateRequest,
    CollectionCreate,
    ParametricRecipe,
    PhotoBookCreateRequest,
)
from mirrormere.secrets import GEMINI_API_KEY_NAME, set_secret
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    execute_cloud_job,
)


def _make_app(
    tmp_path: Path,
    *,
    cloud_transport: Any | None = None,
) -> tuple[Any, BootstrapConfig, Database]:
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
        theme_dir=tmp_path / "no-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        cloud_transport=cloud_transport,
    )
    # Register calendars router locally since app.py wiring occurs on coordinator merge
    app.include_router(calendars_route.router)
    return app, cfg, db


def _write_jpeg(path: Path, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    img.save(path, format="JPEG", quality=88)
    return path


def _chmod_tree(root: Path, *, writable: bool) -> None:
    if not root.exists():
        return
    if writable:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            dp.chmod(dp.stat().st_mode | stat.S_IWUSR)
            for name in dirnames + filenames:
                p = dp / name
                p.chmod(p.stat().st_mode | stat.S_IWUSR)
    else:
        for dirpath, _dirnames, filenames in os.walk(root, topdown=False):
            dp = Path(dirpath)
            for name in filenames:
                p = dp / name
                p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            dp.chmod(dp.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        snap[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return snap


def _insert_asset(
    conn: Any,
    lib_id: int,
    root: Path,
    *,
    rel_path: str,
    width: int = 2400,
    height: int = 1600,
    captured_at: str = "2026-06-15T12:00:00Z",
    rating: int = 4,
    flag: str = "none",
    is_favorite: int = 0,
    sharpness: float = 82.0,
    aesthetic: float = 7.8,
    is_clutter: int = 0,
    burst_group_id: int | None = None,
    user_caption: str | None = None,
    scene_summary: str | None = None,
    tags: list[str] | None = None,
    is_screenshot_or_doc: int = 0,
    city: str | None = None,
    country: str | None = None,
    color: tuple[int, int, int] = (70, 120, 165),
    write_file: bool = True,
    model_cfg_id: int | None = None,
) -> int:
    fpath = root / rel_path
    if write_file:
        _write_jpeg(fpath, (min(width, 640), min(height, 640)), color)
        fsize = fpath.stat().st_size
    else:
        fsize = 12345

    parts = rel_path.split("/")
    dir_path = "/".join(parts[:-1]) if len(parts) > 1 else ""
    filename = parts[-1]
    stem = Path(filename).stem
    ext = Path(filename).suffix.lstrip(".").lower() or "jpg"
    yr = int(captured_at[0:4])
    mo = int(captured_at[5:7])
    dy = int(captured_at[8:10])
    aspect = round(width / max(height, 1), 4)

    aid = int(
        conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, stem, ext,
                media_type, mime_type, file_size, mtime_ns,
                width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day,
                rating, flag, is_favorite, burst_group_id,
                sharpness_score, aesthetic_score, is_clutter_candidate, user_caption
            )
            VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', ?, 1700000000000000000,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                lib_id,
                rel_path,
                dir_path,
                filename,
                stem,
                ext,
                fsize,
                width,
                height,
                aspect,
                captured_at,
                yr,
                mo,
                dy,
                rating,
                flag,
                is_favorite,
                burst_group_id,
                sharpness,
                aesthetic,
                is_clutter,
                user_caption,
            ),
        ).fetchone()["id"]
    )

    if city or country:
        display = ", ".join(p for p in (city, country) if p)
        conn.execute(
            """
            INSERT INTO asset_locations (asset_id, city_name, country_name, display_path, source)
            VALUES (?, ?, ?, ?, 'exif_gps')
            """,
            (aid, city, country, display),
        )

    if scene_summary is not None or tags or is_screenshot_or_doc:
        m_id = model_cfg_id or faces_q.ensure_face_model_config(conn)
        conn.execute(
            """
            INSERT INTO vlm_annotations (
                asset_id, model_config_id, is_active, scene_summary,
                tags_json, is_screenshot_or_doc, aesthetic_tier, raw_response_json
            )
            VALUES (?, ?, 1, ?, ?, ?, 4, '{}')
            """,
            (
                aid,
                m_id,
                scene_summary or "",
                json.dumps(tags or []),
                int(is_screenshot_or_doc),
            ),
        )

    assets_q.sync_asset_search_doc(conn, aid)
    return aid


class _MockDirectorTransport:
    def __init__(self, response_data: dict[str, Any] | Exception) -> None:
        self.response_data = response_data
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        self.calls.append(
            {
                "model_id": model_id,
                "prompt": prompt,
                "image_count": len(images),
                "schema": response_schema,
            }
        )
        if isinstance(self.response_data, Exception):
            raise self.response_data
        return CloudJsonResponse(
            data=self.response_data,
            input_tokens=1200,
            output_tokens=600,
            http_status=200,
        )

    def generate_image_cleanup(self, *args: Any, **kwargs: Any) -> CloudImageResponse:
        raise NotImplementedError

    def list_models(self) -> list[dict[str, Any]]:
        return []

    def test_key(self) -> tuple[bool, str]:
        return True, "ok"


# ---------------------------------------------------------------------------
# 1. Holiday, Liturgical & Family Milestone Engine
# ---------------------------------------------------------------------------


def test_holiday_engine_us_civic_catholic_liturgical_and_family_milestones(tmp_path: Path) -> None:
    # Verify Anonymous Gregorian Easter across known years
    assert cal_q.compute_gregorian_easter(2024) == date(2024, 3, 31)
    assert cal_q.compute_gregorian_easter(2025) == date(2025, 4, 20)
    assert cal_q.compute_gregorian_easter(2026) == date(2026, 4, 5)
    assert cal_q.compute_gregorian_easter(2027) == date(2027, 3, 28)
    assert cal_q.compute_gregorian_easter(2028) == date(2028, 4, 16)

    # Family birthday & anniversary auto-age formatting
    assert (
        cal_q.format_custom_event_label("Evie's Birthday", event_year=2027, origin_year=2015)
        == "Evie's 12th Birthday"
    )
    assert (
        cal_q.format_custom_event_label("Mom & Dad's Anniversary", event_year=2027, origin_year=2002)
        == "Mom & Dad's 25th Anniversary"
    )
    assert (
        cal_q.format_custom_event_label("Wedding Anniversary", event_year=2027, origin_year=2017)
        == "10th Wedding Anniversary"
    )
    assert (
        cal_q.format_custom_event_label("Baby's Birthday", event_year=2027, origin_year=2026)
        == "Baby's 1st Birthday"
    )

    app, _, db = _make_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Civic only
            resp_us = client.get(
                "/api/calendars/holidays/preview?year=2027&holidays_country=US&include_liturgical=false"
            )
            assert resp_us.status_code == 200
            data_us = resp_us.json()
            assert data_us["year"] == 2027
            names_us = {h["name"]: h for h in data_us["holidays"]}
            assert all(h["kind"] == "civic" for h in data_us["holidays"])
            assert names_us["New Year's Day"]["date"] == "2027-01-01"
            assert names_us["Martin Luther King Jr. Day"]["date"] == "2027-01-18"
            assert names_us["Memorial Day"]["date"] == "2027-05-31"
            assert names_us["Juneteenth"]["date"] == "2027-06-19"
            assert names_us["Independence Day"]["date"] == "2027-07-04"
            assert names_us["Thanksgiving"]["date"] == "2027-11-25"
            assert names_us["Mother's Day"]["date"] == "2027-05-09"
            assert names_us["Father's Day"]["date"] == "2027-06-20"
            assert names_us["Halloween"]["date"] == "2027-10-31"

            # US + Catholic Liturgical via include_liturgical=true
            resp_lit = client.get(
                "/api/calendars/holidays/preview?year=2027&holidays_country=US&include_liturgical=true"
            )
            assert resp_lit.status_code == 200
            lit_list = [h for h in resp_lit.json()["holidays"] if h["kind"] == "liturgical"]
            lit_by_name = {h["name"]: h for h in lit_list}
            assert lit_by_name["Epiphany"]["date"] == "2027-01-06"
            assert lit_by_name["Ash Wednesday"]["date"] == "2027-02-10"
            assert lit_by_name["Solemnity of St. Joseph"]["date"] == "2027-03-19"
            assert lit_by_name["Annunciation of the Lord"]["date"] == "2027-03-25"
            assert lit_by_name["Palm Sunday"]["date"] == "2027-03-21"
            assert lit_by_name["Good Friday"]["date"] == "2027-03-26"
            assert lit_by_name["Easter Sunday"]["date"] == "2027-03-28"
            assert lit_by_name["Easter Sunday"]["is_holy_day"] is True
            assert lit_by_name["Ascension Thursday"]["date"] == "2027-05-06"
            assert lit_by_name["Ascension Thursday"]["is_holy_day"] is True
            assert lit_by_name["Pentecost Sunday"]["date"] == "2027-05-16"
            assert lit_by_name["Corpus Christi"]["date"] == "2027-05-27"
            assert lit_by_name["Assumption of Mary"]["date"] == "2027-08-15"
            assert lit_by_name["All Saints' Day"]["date"] == "2027-11-01"
            assert lit_by_name["First Sunday of Advent"]["date"] == "2027-11-28"
            assert lit_by_name["Immaculate Conception"]["date"] == "2027-12-08"
            assert lit_by_name["Christmas (Nativity of the Lord)"]["date"] == "2027-12-25"
            assert lit_by_name["Feast of the Holy Family"]["date"] == "2027-12-26"

            # Same result when encoded in holidays_country=US+Catholic
            resp_plus = client.get(
                "/api/calendars/holidays/preview?year=2027&holidays_country=US%2BCatholic"
            )
            assert resp_plus.status_code == 200
            assert len(resp_plus.json()["holidays"]) == len(resp_lit.json()["holidays"])

            # UK & CA & none
            assert len(client.get("/api/calendars/holidays/preview?year=2027&holidays_country=UK").json()["holidays"]) >= 8
            assert len(client.get("/api/calendars/holidays/preview?year=2027&holidays_country=CA").json()["holidays"]) >= 10
            assert client.get("/api/calendars/holidays/preview?year=2027&holidays_country=none").json()["holidays"] == []
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Calendar CRUD + 300-DPI Print PDF & JPEG ZIP Export + Darkroom Edits + Immutability
# ---------------------------------------------------------------------------


def test_calendar_crud_export_pdf_jpeg_zip_and_read_only_originals(tmp_path: Path) -> None:
    app, _, db = _make_app(tmp_path)
    lib_root = tmp_path / "cal_photos"
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("CalLib", str(lib_root.resolve())),
            ).fetchone()["id"]
        )
        # Write 3 real high-contrast photos (one dark photo we brighten via darkroom edit!)
        a_cover = _insert_asset(
            conn, lib_id, lib_root,
            rel_path="cover.jpg", width=2400, height=1800,
            captured_at="2026-07-04T18:00:00Z", color=(40, 110, 190),
        )
        a_jan = _insert_asset(
            conn, lib_id, lib_root,
            rel_path="jan.jpg", width=2400, height=1800,
            captured_at="2026-01-15T10:00:00Z", color=(30, 30, 30),
        )
        a_jul = _insert_asset(
            conn, lib_id, lib_root,
            rel_path="jul.jpg", width=2400, height=1800,
            captured_at="2026-07-20T14:00:00Z", color=(180, 120, 60),
        )
        # Attach a bright darkroom exposure edit to a_jan so print export proves edits are baked!
        ec_q.save_edit_stack(
            conn,
            a_jan,
            ParametricRecipe(exposure_ev=2.0, contrast=10.0),
            source="user",
        )

    before_snap = _snapshot_tree(lib_root)
    _chmod_tree(lib_root, writable=False)
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # CSRF enforced
            assert client.post("/api/calendars", json={"title": "Blocked"}).status_code == 403

            # Create calendar with US + Catholic liturgical & Evie's Birthday (start_year alias)
            create_resp = client.post(
                "/api/calendars",
                headers=headers,
                json={
                    "title": "Garland Family 2027",
                    "year": 2027,
                    "start_month": 1,
                    "format_preset": "wall_11x17",
                    "vendor_profile": "blurb",
                    "theme": "editorial_paper",
                    "week_start": "sunday",
                    "holidays_country": "US",
                    "include_liturgical": True,
                    "cover_asset_id": a_cover,
                    "custom_events": [
                        {
                            "month": 1,
                            "day": 14,
                            "label": "Evie's Birthday",
                            "kind": "birthday",
                            "start_year": 2015,
                        },
                        {
                            "month": 7,
                            "day": 20,
                            "label": "Mom & Dad's Anniversary",
                            "kind": "anniversary",
                            "origin_year": 2002,
                        },
                    ],
                    "months": [
                        {
                            "month": 1,
                            "asset_id": a_jan,
                            "title": "Winter Light",
                            "caption": "Crisp January morning",
                            "crop_x": 0.4,
                            "crop_y": 0.35,
                            "zoom": 1.25,
                        },
                        {
                            "month": 7,
                            "asset_id": a_jul,
                            "title": "Summer Coast",
                            "caption": "Golden hour pier",
                        },
                    ],
                },
            )
            assert create_resp.status_code == 201
            cal = create_resp.json()
            cal_id = cal["id"]
            assert cal["holidays_country"] == "US"
            assert cal["include_liturgical"] is True
            assert len(cal["months"]) == 12
            assert cal["custom_events"][0]["formatted_label"] == "Evie's 12th Birthday"
            assert cal["custom_events"][1]["formatted_label"] == "Mom & Dad's 25th Anniversary"

            # Verify DB persisted US+Catholic cleanly without needing extra columns
            with db.read_conn() as rconn:
                raw_col = rconn.execute(
                    "SELECT holidays_country FROM calendar_projects WHERE id = ?", (cal_id,)
                ).fetchone()["holidays_country"]
                assert raw_col == "US+Catholic"

            # List & Get
            assert len(client.get("/api/calendars").json()["items"]) == 1
            fetched = client.get(f"/api/calendars/{cal_id}").json()
            assert fetched["months"][0]["asset_id"] == a_jan
            assert fetched["months"][0]["zoom"] == 1.25

            # Export PDF (13 pages: Cover + 12 months, exact Blurb 11x17 + 2*3.175mm bleed MediaBox)
            pdf_exp = client.post(
                f"/api/calendars/{cal_id}/export",
                headers=headers,
                json={"format": "pdf", "dpi": 300},
            )
            assert pdf_exp.status_code == 200
            pdf_meta = pdf_exp.json()
            assert pdf_meta["page_count"] == 13
            assert pdf_meta["format"] == "pdf"
            assert pdf_meta["byte_size"] > 2000
            assert pdf_meta["download_url"].startswith(f"/api/calendars/{cal_id}/exports/")

            dl_pdf = client.get(pdf_meta["download_url"])
            assert dl_pdf.status_code == 200
            assert dl_pdf.headers["content-type"].startswith("application/pdf")
            assert dl_pdf.content.startswith(b"%PDF-")
            page_markers = re.findall(rb"/Type\s*/Page\b(?!s)", dl_pdf.content)
            assert len(page_markers) == 13

            mediabox = re.search(
                rb"/MediaBox\s*\[\s*0(?:\.0+)?\s+0(?:\.0+)?\s+([0-9.]+)\s+([0-9.]+)\s*\]",
                dl_pdf.content,
            )
            assert mediabox is not None
            expected_w_pt = (279.4 + 2.0 * 3.175) * 72.0 / 25.4
            expected_h_pt = (431.8 + 2.0 * 3.175) * 72.0 / 25.4
            assert abs(float(mediabox.group(1)) - expected_w_pt) < 1.5
            assert abs(float(mediabox.group(2)) - expected_h_pt) < 1.5

            # Path traversal denied with 403
            assert client.get(f"/api/calendars/{cal_id}/exports/..evil.pdf").status_code == 403

            # Patch to desk_8x6 + saal + dark_gallery + monday week start + disable liturgical
            upd = client.patch(
                f"/api/calendars/{cal_id}",
                headers=headers,
                json={
                    "format_preset": "desk_8x6",
                    "vendor_profile": "saal",
                    "theme": "dark_gallery",
                    "week_start": "monday",
                    "include_liturgical": False,
                },
            )
            assert upd.status_code == 200
            upd_data = upd.json()
            assert upd_data["format_preset"] == "desk_8x6"
            assert upd_data["vendor_profile"] == "saal"
            assert upd_data["include_liturgical"] is False
            assert upd_data["holidays_country"] == "US"

            # Export 300-DPI JPEG ZIP & verify darkroom edit brightened January's photo panel!
            zip_exp = client.post(
                f"/api/calendars/{cal_id}/export",
                headers=headers,
                json={"format": "jpeg_zip", "dpi": 150},
            )
            assert zip_exp.status_code == 200
            zip_meta = zip_exp.json()
            assert zip_meta["page_count"] == 13
            assert zip_meta["filename"].endswith(".zip")

            dl_zip = client.get(zip_meta["download_url"])
            assert dl_zip.status_code == 200
            with zipfile.ZipFile(io.BytesIO(dl_zip.content), "r") as zf:
                names = sorted(zf.namelist())
                assert "00_cover.jpg" in names
                assert "01_2027-01.jpg" in names
                assert "12_2027-12.jpg" in names
                assert "preflight.txt" in names
                with Image.open(io.BytesIO(zf.read("01_2027-01.jpg"))) as jan_im:
                    assert jan_im.format == "JPEG"
                    assert round(jan_im.info["dpi"][0]) == 150
                    # Top photo half started as RGB(30,30,30), brightened by +2.0 EV -> well above 50
                    top_sample = np.asarray(jan_im.crop((20, 20, 120, 120)), dtype=np.float32)
                    assert float(top_sample.mean()) > 55.0

            # Delete calendar
            del_r = client.delete(f"/api/calendars/{cal_id}", headers=headers)
            assert del_r.status_code == 200 and del_r.json() == {"deleted": True}
            assert client.get(f"/api/calendars/{cal_id}").status_code == 404

        # Source library strictly untouched!
        assert _snapshot_tree(lib_root) == before_snap
    finally:
        _chmod_tree(lib_root, writable=True)
        db.close()


# ---------------------------------------------------------------------------
# 3. Prompt-Driven AI Print Curator (Quality Pre-Filter, Local Smarts & Cloud AI Director)
# ---------------------------------------------------------------------------


def test_print_curator_prefilter_local_smarts_and_cloud_director(tmp_path: Path) -> None:
    mock_transport = _MockDirectorTransport({})
    app, cfg, db = _make_app(tmp_path, cloud_transport=mock_transport)
    lib_root = tmp_path / "curator_lib"

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("CurateLib", str(lib_root.resolve())),
            ).fetchone()["id"]
        )
        m_cfg = faces_q.ensure_face_model_config(conn)
        evie = faces_q.create_person(conn, "Evie")
        matt = faces_q.create_person(conn, "Matt")
        emb = np.ones(512, dtype=np.float32).tobytes()

        # Excluded candidates: clutter, blinking, screenshot, receipt, doc_flag, sensitive bath tag, lowres
        bad_clutter = _insert_asset(
            conn, lib_id, lib_root, rel_path="bad/clutter.jpg", is_clutter=1, rating=5, model_cfg_id=m_cfg
        )
        bad_blink = _insert_asset(
            conn, lib_id, lib_root, rel_path="bad/blink.jpg", rating=5, model_cfg_id=m_cfg
        )
        conn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, person_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, det_score, quality_score, embedding_f32, assignment_state, is_blinking
            )
            VALUES (?, ?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.99, 0.9, ?, 'user_confirmed', 1)
            """,
            (bad_blink, m_cfg, evie.id, emb),
        )
        bad_screenshot = _insert_asset(
            conn, lib_id, lib_root, rel_path="Screenshots/screenshot_2026.png", rating=5, model_cfg_id=m_cfg
        )
        bad_receipt = _insert_asset(
            conn, lib_id, lib_root, rel_path="scans/receipt_grocery.jpg", rating=5, model_cfg_id=m_cfg
        )
        bad_vlm_doc = _insert_asset(
            conn, lib_id, lib_root, rel_path="misc/page1.jpg",
            scene_summary="Tax document scan", is_screenshot_or_doc=1, rating=5, model_cfg_id=m_cfg
        )
        bad_sensitive = _insert_asset(
            conn, lib_id, lib_root, rel_path="home/kids_tub.jpg",
            scene_summary="Bubble bath playtime", tags=["bath", "indoor"], rating=5, model_cfg_id=m_cfg
        )
        bad_lowres = _insert_asset(
            conn, lib_id, lib_root, rel_path="tiny/thumb.jpg", width=480, height=320, rating=5, model_cfg_id=m_cfg
        )
        excluded_all = {
            bad_clutter, bad_blink, bad_screenshot, bad_receipt, bad_vlm_doc, bad_sensitive, bad_lowres
        }

        # Burst group of 3 frames -> ONLY sharpest/highest-rated frame should survive!
        bg_id = int(
            conn.execute(
                """
                INSERT INTO burst_groups (library_id, started_at_utc, ended_at_utc, frame_count)
                VALUES (?, '2026-06-10T10:00:01Z', '2026-06-10T10:00:03Z', 3)
                RETURNING id
                """,
                (lib_id,),
            ).fetchone()["id"]
        )
        burst_weak = _insert_asset(
            conn, lib_id, lib_root, rel_path="trip/burst_1.jpg",
            captured_at="2026-06-10T10:00:01Z", burst_group_id=bg_id, rating=2, sharpness=35.0, aesthetic=4.0,
            scene_summary="Summer hike trail blurry", model_cfg_id=m_cfg,
        )
        burst_best = _insert_asset(
            conn, lib_id, lib_root, rel_path="trip/burst_2.jpg",
            captured_at="2026-06-10T10:00:02Z", burst_group_id=bg_id, rating=5, sharpness=96.0, aesthetic=9.4,
            scene_summary="Evie smiling on sunny summer mountain trail", model_cfg_id=m_cfg,
        )
        burst_mid = _insert_asset(
            conn, lib_id, lib_root, rel_path="trip/burst_3.jpg",
            captured_at="2026-06-10T10:00:03Z", burst_group_id=bg_id, rating=3, sharpness=60.0, aesthetic=6.0,
            scene_summary="Summer hike trail mid", model_cfg_id=m_cfg,
        )

        # Rapid-fire duplicate timestamps within 3s (non-burst) -> collapse to best
        rapid_weak = _insert_asset(
            conn, lib_id, lib_root, rel_path="park/dup_a.jpg",
            captured_at="2026-04-12T15:00:00Z", rating=2, sharpness=40.0, aesthetic=4.5,
            scene_summary="Spring cherry blossoms in park", model_cfg_id=m_cfg,
        )
        rapid_best = _insert_asset(
            conn, lib_id, lib_root, rel_path="park/dup_b.jpg",
            captured_at="2026-04-12T15:00:02Z", rating=5, sharpness=92.0, aesthetic=9.0,
            scene_summary="Spring cherry blossoms and flowers in garden", model_cfg_id=m_cfg,
        )

        # 12 clean seasonal high-res photos (one hero + one alternate per month!)
        seasonal_summaries = {
            1: ("Snowy winter cabin and ski morning", "Aspen"),
            2: ("Cozy winter fireplace and Valentine heart cookies", "Denver"),
            3: ("Early spring rain and fresh green meadow", "Portland"),
            4: ("Spring tulip garden and cherry blossoms", "Seattle"),
            5: ("Sunny spring flowers picnic in the park", "Austin"),
            6: ("Summer lake swimming and sunshine", "Tahoe"),
            7: ("Summer beach sunset and July fireworks", "Monterey"),
            8: ("Summer mountain hike coastal trail", "Big Sur"),
            9: ("Early autumn apple orchard harvest", "Vermont"),
            10: ("Autumn pumpkin patch and golden fall foliage", "Stowe"),
            11: ("Autumn Thanksgiving family feast and amber leaves", "Boston"),
            12: ("Snowy Christmas tree lights holiday evening", "Burlington"),
        }
        hero_by_month: dict[int, int] = {}
        for mo, (summary, city) in seasonal_summaries.items():
            # Primary high-res landscape hero
            h_id = _insert_asset(
                conn, lib_id, lib_root,
                rel_path=f"year/m{mo:02d}_hero.jpg",
                width=3600, height=2400,
                captured_at=f"2026-{mo:02d}-15T16:30:00Z",
                rating=5, flag="pick", sharpness=91.0, aesthetic=9.1,
                scene_summary=summary, city=city, country="USA", model_cfg_id=m_cfg,
            )
            hero_by_month[mo] = h_id
            # Secondary portrait candidate in same month (for runner-ups & book split slots!)
            _insert_asset(
                conn, lib_id, lib_root,
                rel_path=f"year/m{mo:02d}_portrait.jpg",
                width=2000, height=3000,
                captured_at=f"2026-{mo:02d}-22T11:00:00Z",
                rating=4, sharpness=85.0, aesthetic=8.2,
                scene_summary=f"Candid portrait during {summary.lower()}", city=city, country="USA",
                model_cfg_id=m_cfg,
            )

        # Tag Evie and Matt on two heroes so cloud pseudonymization is thoroughly verified
        conn.execute(
            """
            INSERT INTO face_detections (
                asset_id, model_config_id, person_id, bbox_x, bbox_y, bbox_w, bbox_h,
                landmarks_5pt_json, det_score, quality_score, embedding_f32, assignment_state
            )
            VALUES (?, ?, ?, 0.2, 0.2, 0.2, 0.2, '[]', 0.99, 0.95, ?, 'user_confirmed'),
                   (?, ?, ?, 0.4, 0.2, 0.2, 0.2, '[]', 0.98, 0.94, ?, 'user_confirmed')
            """,
            (hero_by_month[7], m_cfg, evie.id, emb, hero_by_month[12], m_cfg, matt.id, emb),
        )
        conn.execute(
            "UPDATE assets SET user_caption = 'Evie on the beach at sunset' WHERE id = ?",
            (hero_by_month[7],),
        )
        conn.execute(
            "UPDATE assets SET user_caption = 'Matt by the Christmas tree' WHERE id = ?",
            (hero_by_month[12],),
        )

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # --- A. Local Smarts Calendar Curation ---
            cal = client.post(
                "/api/calendars",
                headers=headers,
                json={"title": "2027 Seasonal", "year": 2027},
            ).json()
            cal_id = cal["id"]

            preview = client.post(
                f"/api/calendars/{cal_id}/curate",
                headers=headers,
                json={
                    "prompt": "Seasonal family outdoor highlights",
                    "engine": "local",
                    "apply": False,
                },
            )
            assert preview.status_code == 200
            pdata = preview.json()
            assert pdata["engine_used"] == "local"
            assert pdata["applied"] is False
            assert pdata["candidate_count"] >= 24
            assert len(pdata["picks"]) == 13  # cover + 12 months

            picked_ids = {p["asset_id"] for p in pdata["picks"]}
            # Zero excluded/clutter/blink/scan/sensitive/lowres/weak-burst/weak-rapid assets!
            assert picked_ids.isdisjoint(excluded_all)
            assert burst_weak not in picked_ids
            assert burst_mid not in picked_ids
            assert rapid_weak not in picked_ids
            assert rapid_best != burst_best

            # Verify every slot has a crisp rationale and runner-ups (up to 4)
            by_slot = {p["slot_key"]: p for p in pdata["picks"]}
            assert "cover" in by_slot
            for mo in range(1, 13):
                slot_pick = by_slot[f"month_{mo}"]
                assert slot_pick["month"] == mo
                assert slot_pick["rationale"]
                assert 1 <= len(slot_pick["runner_ups"]) <= 4
                # All runner-ups also exclude bad photos
                for ru in slot_pick["runner_ups"]:
                    assert ru["asset_id"] not in excluded_all

            # Preview did NOT mutate DB yet
            assert client.get(f"/api/calendars/{cal_id}").json()["cover_asset_id"] is None

            # Apply with a runner-up swap override via selected_overrides (matching UI contract)
            swapped_ru_id = by_slot["month_1"]["runner_ups"][0]["asset_id"]
            applied = client.post(
                f"/api/calendars/{cal_id}/curate",
                headers=headers,
                json={
                    "prompt": "Seasonal family outdoor highlights",
                    "engine": "local",
                    "apply": True,
                    "selected_overrides": {"month_1": swapped_ru_id},
                },
            )
            assert applied.status_code == 200
            assert applied.json()["applied"] is True
            persisted_cal = client.get(f"/api/calendars/{cal_id}").json()
            assert persisted_cal["cover_asset_id"] is not None
            assert persisted_cal["cover_rationale"]
            assert len(persisted_cal["cover_runner_ups"]) >= 1
            assert persisted_cal["months"][0]["asset_id"] == swapped_ru_id
            assert persisted_cal["months"][0]["rationale"]

            # --- B. Local Smarts Photo Book Curation ---
            book = client.post(
                "/api/books",
                headers=headers,
                json={"title": "Year in Review"},
            ).json()
            book_id = book["id"]

            bcur = client.post(
                f"/api/books/{book_id}/curate",
                headers=headers,
                json={
                    "prompt": "Year in Review coastal and mountain highlights",
                    "engine": "local",
                    "target_spreads": 8,
                    "apply": True,
                },
            )
            assert bcur.status_code == 200
            bdata = bcur.json()
            assert bdata["engine_used"] == "local"
            assert bdata["applied"] is True
            assert len(bdata["picks"]) >= 8
            book_picked_ids = [p["asset_id"] for p in bdata["picks"]]
            assert len(book_picked_ids) == len(set(book_picked_ids))  # unique assets across slots
            assert set(book_picked_ids).isdisjoint(excluded_all)
            assert bdata["picks"][0]["template"] == "cover"
            assert any(p["template"] in ("2up_asymmetric", "4up_grid", "1up_full_bleed") for p in bdata["picks"][1:])
            assert all(p["rationale"] and len(p["runner_ups"]) >= 1 for p in bdata["picks"])

            book_detail = client.get(f"/api/books/{book_id}").json()
            assert book_detail["spread_count"] >= 4
            assert book_detail["slot_count"] == len(bdata["picks"])

            # --- C. Cloud AI Director Mode + Offline Guard + Pseudonymization + Fallback ---
            # 1) Global Offline Mode strictly blocks cloud director (403)
            with db.write_tx() as wconn:
                settings_q.patch_settings(wconn, {"offline_mode": "true"})
            off_resp = client.post(
                f"/api/books/{book_id}/curate",
                headers=headers,
                json={"prompt": "Coastal highlights", "engine": "cloud", "apply": False},
            )
            assert off_resp.status_code == 403

            with db.write_tx() as wconn:
                settings_q.patch_settings(wconn, {"offline_mode": "false"})

            # 2) Pseudonymized Cloud Director with mocked response + hallucinated asset dropped
            mock_transport.response_data = {
                "title_suggestion": "Adventures with Person_A and Person_B",
                "narrative_summary": "A vivid year following Person_A on the coast and Person_B in winter.",
                "picks": [
                    {
                        "slot_key": "cover",
                        "spread_index": 0,
                        "template": "cover",
                        "title": "Person_A by the Sea",
                        "caption": "Person_A laughing at sunset",
                        "asset_id": hero_by_month[7],
                        "rationale": "Radiant golden light around Person_A",
                    },
                    {
                        "slot_key": "spread_1_slot_0",
                        "spread_index": 1,
                        "template": "1up_full_bleed",
                        "title": "Winter Glow with Person_B",
                        "caption": "Person_B beside the tree",
                        "asset_id": hero_by_month[12],
                        "rationale": "Warm holiday atmosphere with Person_B",
                    },
                    {
                        "slot_key": "spread_2_slot_0",
                        "spread_index": 2,
                        "template": "1up_full_bleed",
                        "title": "Hallucinated",
                        "caption": "Should be dropped",
                        "asset_id": 999999,
                        "rationale": "Invalid",
                    },
                ],
            }
            cloud_resp = client.post(
                f"/api/books/{book_id}/curate",
                headers=headers,
                json={
                    "prompt": "Highlight Evie and Matt across the seasons",
                    "engine": "cloud",
                    "pseudonymize_people": True,
                    "apply": False,
                },
            )
            assert cloud_resp.status_code == 200
            cdata = cloud_resp.json()
            assert cdata["engine_used"] == "cloud"
            assert len(mock_transport.calls) == 1
            sent_prompt = mock_transport.calls[0]["prompt"]
            # Real names NEVER leaked to cloud! (word-boundary check so "review" isn't confused with "evie")
            assert not re.search(r"\bevie\b", sent_prompt, re.IGNORECASE)
            assert not re.search(r"\bmatt\b", sent_prompt, re.IGNORECASE)
            assert "Person_A" in sent_prompt
            assert "Person_B" in sent_prompt

            # Returned strings unmapped cleanly back to real names & hallucinated ID dropped
            assert "Evie" in cdata["title_suggestion"]
            assert "Matt" in cdata["title_suggestion"]
            assert "Person_A" not in cdata["narrative_summary"]
            assert [p["asset_id"] for p in cdata["picks"]] == [hero_by_month[7], hero_by_month[12]]
            assert "Evie" in cdata["picks"][0]["title"]
            assert "Matt" in cdata["picks"][1]["rationale"]

            # 3) Malformed cloud output gracefully falls back to Local Smarts
            mock_transport.response_data = {"unexpected": "garbage"}
            fb_resp = client.post(
                f"/api/calendars/{cal_id}/curate",
                headers=headers,
                json={"prompt": "Seasonal", "engine": "cloud", "apply": False},
            )
            assert fb_resp.status_code == 200
            fb_data = fb_resp.json()
            assert fb_data["engine_used"] == "local"
            assert "fallback" in fb_data["model_name"]
            assert len(fb_data["picks"]) == 13
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. 250-Candidate Cap Verification (Print Curator + Legacy cloud_book_curate)
# ---------------------------------------------------------------------------


def test_250_candidate_pool_for_print_curator_and_legacy_cloud_book_curate(tmp_path: Path) -> None:
    app, cfg, db = _make_app(tmp_path)
    lib_root = tmp_path / "big_lib"
    set_secret(GEMINI_API_KEY_NAME, "AIzaBigPoolTestKey1234", data_dir=cfg.data_dir, use_keyring=False)

    # Create one tiny reusable JPEG file on disk and point 270 catalog entries across 12 months
    sample_jpg = _write_jpeg(lib_root / "template.jpg", (160, 120), (85, 130, 175))
    created_ids: list[int] = []

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("BigLib", str(lib_root.resolve())),
            ).fetchone()["id"]
        )
        m_cfg = faces_q.ensure_face_model_config(conn)
        for i in range(270):
            mo = (i % 12) + 1
            dy = (i % 25) + 1
            hr = (i // 12) % 24
            rel = f"m{mo:02d}/img_{i:03d}.jpg"
            # Symlink to template.jpg so proxy generation works if invoked without creating 270 JPEGs
            dest = lib_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(sample_jpg, dest)
            aid = _insert_asset(
                conn, lib_id, lib_root,
                rel_path=rel,
                width=2400, height=1600,
                captured_at=f"2026-{mo:02d}-{dy:02d}T{hr:02d}:{(i % 60):02d}:00Z",
                rating=(i % 5) + 1,
                sharpness=70.0 + (i % 25),
                aesthetic=7.0 + (i % 3),
                scene_summary=f"Scenic outdoor moment {i} in month {mo}",
                write_file=False,
                model_cfg_id=m_cfg,
            )
            created_ids.append(aid)

        col = col_q.create_collection(
            conn,
            CollectionCreate(name="Big Year 270", kind="manual"),
        )
        conn.executemany(
            "INSERT INTO collection_assets (collection_id, asset_id, sort_order) VALUES (?, ?, ?)",
            [(col.id, aid, idx) for idx, aid in enumerate(created_ids)],
        )
        book = books_q.create_photo_book(
            conn,
            PhotoBookCreateRequest(title="Big Year Book", source_collection_id=col.id),
        )

        # Verify legacy cloud_book_curate estimate supports 250 candidates (NOT capped at 40/60/150!)
        est = ec_q.estimate_cloud_operation(
            conn,
            CloudEstimateRequest(
                operation_type="cloud_book_curate",
                book_id=book.id,
                asset_ids=created_ids,
                pseudonymize_people=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )
        assert est.asset_count == 250
        assert len(est.asset_ids) == 250

        ap = ec_q.create_cloud_approval_and_job(
            conn,
            CloudApproveRequest(
                operation_type="cloud_book_curate",
                book_id=book.id,
                asset_ids=created_ids,
                pseudonymize_people=True,
                user_confirmed=True,
            ),
            data_dir=cfg.data_dir,
            use_keyring=False,
        )
        payload_row = conn.execute(
            "SELECT id, payload_json FROM jobs WHERE approval_id = ?", (ap.approval_id,)
        ).fetchone()
        job_id = int(payload_row["id"])
        job_payload = json.loads(str(payload_row["payload_json"]))

    # Execute legacy cloud_book_curate with 250 candidates via mocked transport
    mock_legacy = _MockDirectorTransport(
        {
            "narrative_arc_summary": "A full 250-candidate epic year.",
            "spreads": [
                {
                    "template": "cover",
                    "chapter_title": "Year 2026",
                    "caption": "Opening cover",
                    "slots": [{"slot_index": 0, "asset_id": est.asset_ids[0], "caption": "Cover"}],
                },
                {
                    "template": "1up_full_bleed",
                    "chapter_title": "Finale",
                    "caption": "Candidate #250 included!",
                    "slots": [{"slot_index": 0, "asset_id": est.asset_ids[-1], "caption": "Last pick"}],
                },
            ],
        }
    )
    exec_res = execute_cloud_job(
        db,
        cfg,
        job_id=job_id,
        job_type="cloud_book_curate",
        approval_id=ap.approval_id,
        payload=job_payload,
        transport=mock_legacy,
        use_keyring=False,
    )
    assert exec_res["spread_count"] == 2
    assert len(mock_legacy.calls) == 1
    # All 250 candidates included in metadata prompt, while multimodal attachments stay bounded <= 60
    assert str(est.asset_ids[-1]) in mock_legacy.calls[0]["prompt"]
    assert mock_legacy.calls[0]["image_count"] == 60

    # Also verify new Print Curator endpoint receives full 250-candidate pool!
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            res = client.post(
                f"/api/books/{book.id}/curate",
                headers={CSRF_HEADER: csrf},
                json={"prompt": "Scenic outdoor highlights", "engine": "local", "apply": False},
            )
            assert res.status_code == 200
            assert res.json()["candidate_count"] == 250
    finally:
        db.close()
