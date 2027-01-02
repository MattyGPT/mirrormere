"""End-to-end tests for Public Share Proofing Loop:
- Guest proofing notes (POST /s/{token}/notes, password-cookie gated, revoked/missing guards)
- Owner notes & enriched favorites endpoints (GET /api/share/links/{id}/notes & /favorites with pick_goal_count)
- 1-click Photo Book creation from guest picks & notes (POST /api/books/from-share/{link_id})
- 1-click Printable Calendar creation from guest picks & notes (POST /api/calendars/from-share/{link_id})
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.routes import calendars as calendars_route
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q


def _make_proofing_app(tmp_path: Path) -> tuple[Any, BootstrapConfig, Database]:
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
    )
    # Register calendars router locally since app.py wiring happens on coordinator merge
    app.include_router(calendars_route.router)
    return app, cfg, db


def _seed_share_photos(db: Database, root: Path) -> list[int]:
    root.mkdir(parents=True, exist_ok=True)
    specs = [
        ("01_jan.jpg", "2026-01-12T10:00:00Z", (60, 95, 160)),
        ("02_may.jpg", "2026-05-18T14:00:00Z", (75, 155, 85)),
        ("03_aug.jpg", "2026-08-22T18:30:00Z", (210, 130, 60)),
        ("04_dec.jpg", "2026-12-24T20:00:00Z", (145, 55, 70)),
    ]
    ids: list[int] = []
    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("ProofingLib", str(root.resolve())),
            ).fetchone()["id"]
        )
        for fname, cap_iso, color in specs:
            fpath = root / fname
            Image.new("RGB", (1600, 1200), color=color).save(fpath, format="JPEG", quality=88)
            aid = int(
                conn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        width, height, aspect_ratio,
                        captured_at_utc, captured_year, captured_month, captured_day
                    )
                    VALUES (?, ?, '', ?, ?, 'jpg', 'photo', 'image/jpeg', ?, 1700000000000000000,
                            1600, 1200, 1.3333, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        lib_id,
                        fname,
                        fname,
                        Path(fname).stem,
                        fpath.stat().st_size,
                        cap_iso,
                        int(cap_iso[0:4]),
                        int(cap_iso[5:7]),
                        int(cap_iso[8:10]),
                    ),
                ).fetchone()["id"]
            )
            assets_q.sync_asset_search_doc(conn, aid)
            ids.append(aid)
    return ids


def test_public_share_proofing_notes_password_gate_and_print_creation(tmp_path: Path) -> None:
    app, _, db = _make_proofing_app(tmp_path)
    a1, a2, a3, a4 = _seed_share_photos(db, tmp_path / "proofing_photos")

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Create a password-protected share link with pick_goal_count=20 (a1, a2, a3 in share; a4 NOT in share)
            create_resp = client.post(
                "/api/share/links",
                headers=headers,
                json={
                    "title": "Family Portrait Proofing",
                    "slug": "family-proofing-2026",
                    "asset_ids": [a1, a2, a3],
                    "password": "secret-proof-pass",
                    "allow_favorites": True,
                    "pick_goal_count": 20,
                    "publish_to_edge": False,
                },
            )
            assert create_resp.status_code == 200
            link = create_resp.json()
            link_id = link["id"]
            assert link["pick_goal_count"] == 20

            # Verify pick_goal_count persists on GET /api/share/links
            listed = client.get("/api/share/links").json()["links"]
            assert listed[0]["pick_goal_count"] == 20

            # 2. Unauthenticated guest CANNOT post proofing notes (401)
            blocked_note = client.post(
                "/s/family-proofing-2026/notes",
                json={"asset_id": a2, "guest_name": "Grandma", "note_text": "Frame this one!"},
            )
            assert blocked_note.status_code == 401

            # Unlock via /s/{slug}/unlock -> sets HttpOnly cookie
            unlock_resp = client.post(
                "/s/family-proofing-2026/unlock",
                json={"password": "secret-proof-pass"},
            )
            assert unlock_resp.status_code == 200
            assert unlock_resp.json()["unlocked"] is True

            # 3. Asset outside the shared link is strictly rejected (404)
            outside_note = client.post(
                "/s/family-proofing-2026/notes",
                json={"asset_id": a4, "guest_name": "Grandma", "note_text": "Not in album"},
            )
            assert outside_note.status_code == 404

            # 4. Guest 1 (Mom) favorites a2 & a3 and leaves a note on a2
            fav_m1 = client.post(
                "/s/family-proofing-2026/favorites",
                json={"asset_id": a2, "visitor_name": "Mom"},
            )
            assert fav_m1.status_code == 200
            fav_m2 = client.post(
                "/s/family-proofing-2026/favorites",
                json={"asset_id": a3, "visitor_name": "Mom", "note": "Great golden light"},
            )
            assert fav_m2.status_code == 200

            note1 = client.post(
                "/s/family-proofing-2026/notes",
                json={
                    "asset_id": a2,
                    "guest_name": "Mom",
                    "note_text": "Please make this the book cover!",
                },
            )
            assert note1.status_code == 200
            n1_data = note1.json()
            assert n1_data["share_link_id"] == link_id
            assert n1_data["asset_id"] == a2
            assert n1_data["guest_name"] == "Mom"
            assert n1_data["note_text"] == "Please make this the book cover!"
            assert n1_data["created_at"]

            # Guest 2 (Dad, fresh visitor cookie) also favorites a2 so a2 has 2 votes > a3 (1 vote)
            with TestClient(app) as guest2:
                assert guest2.post(
                    "/s/family-proofing-2026/unlock",
                    json={"password": "secret-proof-pass"},
                ).status_code == 200
                assert guest2.post(
                    "/s/family-proofing-2026/favorites",
                    json={"asset_id": a2, "visitor_name": "Dad"},
                ).status_code == 200
                assert guest2.post(
                    "/s/family-proofing-2026/notes",
                    json={
                        "asset_id": a2,
                        "guest_name": "Dad",
                        "note_text": "Crop slightly tighter on the left.",
                    },
                ).status_code == 200

            # 5. Owner notes endpoint returns pick_goal_count & all proofing notes
            notes_resp = client.get(f"/api/share/links/{link_id}/notes")
            assert notes_resp.status_code == 200
            notes_data = notes_resp.json()
            assert notes_data["link_id"] == link_id
            assert notes_data["pick_goal_count"] == 20
            assert len(notes_data["notes"]) == 3  # Mom on a3 (via fav), Mom on a2, Dad on a2
            assert all(n["filename"] for n in notes_data["notes"])

            # 6. Enriched owner favorites endpoint stays backwards-compatible AND exposes pick_goal_count + notes
            favs_resp = client.get(f"/api/share/links/{link_id}/favorites")
            assert favs_resp.status_code == 200
            favs_data = favs_resp.json()
            assert favs_data["link_id"] == link_id
            assert favs_data["total_favorites"] == 3
            assert favs_data["pick_goal_count"] == 20
            assert len(favs_data["notes"]) == 3
            # Ordered by favorite count DESC: a2 (2 votes) first, a3 (1 vote) second
            assert [it["asset_id"] for it in favs_data["items"]] == [a2, a3]
            assert favs_data["items"][0]["count"] == 2
            assert set(favs_data["items"][0]["visitors"]) == {"Mom", "Dad"}
            assert len(favs_data["items"][0]["notes"]) == 2
            assert len(favs_data["items"][1]["notes"]) == 1

            # 7. Create Photo Book from guest picks WITH guest notes as captions
            book_resp = client.post(
                f"/api/books/from-share/{link_id}",
                headers=headers,
                json={"title": "Proofed Family Book", "include_guest_notes": True},
            )
            assert book_resp.status_code == 201
            book = book_resp.json()
            assert book["title"] == "Proofed Family Book"
            # Cover slot should get top-voted a2, next spread gets a3 (unhearted a1 excluded!)
            placed_slots = [sl for sp in book["spreads"] for sl in sp["slots"] if sl["asset_id"] is not None]
            assert [sl["asset_id"] for sl in placed_slots] == [a2, a3]
            assert "Please make this the book cover!" in (placed_slots[0]["caption"] or "")
            assert "Crop slightly tighter on the left." in (placed_slots[0]["caption"] or "")
            assert "Great golden light" in (placed_slots[1]["caption"] or "")

            # Create Photo Book WITHOUT guest notes & default title
            book_no_notes = client.post(
                f"/api/books/from-share/{link_id}",
                headers=headers,
                json={"include_guest_notes": False},
            )
            assert book_no_notes.status_code == 201
            bnn_slots = [
                sl
                for sp in book_no_notes.json()["spreads"]
                for sl in sp["slots"]
                if sl["asset_id"] is not None
            ]
            assert all(sl["caption"] is None for sl in bnn_slots)

            # 8. Create Printable Calendar from guest picks (cover = top-voted a2, months matched to May/Aug!)
            cal_resp = client.post(
                f"/api/calendars/from-share/{link_id}",
                headers=headers,
                json={"title": "Proofed 2027 Calendar", "year": 2027, "start_month": 1},
            )
            assert cal_resp.status_code == 201
            cal = cal_resp.json()
            assert cal["title"] == "Proofed 2027 Calendar"
            assert cal["year"] == 2027
            assert cal["cover_asset_id"] == a2
            month_map = {m["month"]: m for m in cal["months"]}
            assert month_map[5]["asset_id"] == a2
            assert "Please make this the book cover!" in (month_map[5]["caption"] or "")
            assert month_map[8]["asset_id"] == a3
            assert "Great golden light" in (month_map[8]["caption"] or "")

            # 9. Revoking share link immediately blocks new guest proofing notes (410)
            assert client.delete(f"/api/share/links/{link_id}", headers=headers).status_code == 200
            revoked_note = client.post(
                "/s/family-proofing-2026/notes",
                json={"asset_id": a2, "guest_name": "Mom", "note_text": "Too late"},
            )
            assert revoked_note.status_code == 410
    finally:
        db.close()
