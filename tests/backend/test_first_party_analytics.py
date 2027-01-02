"""Comprehensive tests for Mirrormere built-in first-party analytics (migration, privacy, beacons, queries, rollups, auth)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from mirrormere import auth as auth_core
from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import analytics as analytics_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import sharing as sharing_q
from mirrormere.models import LibraryCreate


def _setup_app(tmp_path: Path) -> tuple[Database, BootstrapConfig, TestClient, str, int, int, str]:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    lib_dir = tmp_path / "photos"
    lib_dir.mkdir(parents=True, exist_ok=True)
    img_path = lib_dir / "sunset.jpg"
    Image.new("RGB", (64, 48), (180, 120, 90)).save(img_path, "JPEG")

    cfg = BootstrapConfig(data_dir=data_dir, cache_dir=cache_dir)
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    with db.write_tx() as conn:
        auth_core.ensure_auth_tables(conn)
        lib = libs_q.create_library(conn, LibraryCreate(name="Main", root_path=str(lib_dir)))
        lib_id = int(lib.id)
        cur = conn.execute(
            """
            INSERT INTO assets (
                library_id, rel_path, dir_path, filename, ext, stem, media_type, mime_type,
                file_size, mtime_ns, width, height, aspect_ratio,
                captured_at_utc, captured_year, captured_month, captured_day
            )
            VALUES (
                ?, 'sunset.jpg', '', 'sunset.jpg', '.jpg', 'sunset', 'photo', 'image/jpeg',
                ?, ?, 64, 48, 1.333, '2026-12-12T18:00:00.000Z', 2026, 12, 12
            )
            """,
            (lib_id, img_path.stat().st_size, img_path.stat().st_mtime_ns),
        )
        asset_id = int(cur.lastrowid)
        link = sharing_q.create_shared_link(
            conn,
            title="Autumn Horizons",
            asset_ids=[asset_id],
            allow_download=True,
            allow_favorites=True,
            slug="autumn-horizons",
        )
        link_id = int(link["id"])
        token = str(link["token"])

    csrf = "test-csrf-token-analytics"
    app = create_app(
        config=cfg,
        db=db,
        csrf_token=csrf,
        allow_test_hosts=True,
        enable_theme_watcher=False,
        pipeline_sse_interval_sec=0.0,
        use_keyring=False,
    )
    client = TestClient(app)
    return db, cfg, client, csrf, asset_id, link_id, token


def test_classifiers_privacy_hashing_and_referrers() -> None:
    salt = "a" * 64
    t1 = datetime(2027, 1, 2, 10, 15, tzinfo=UTC)
    t2 = datetime(2027, 1, 3, 10, 15, tzinfo=UTC)
    v1, s1 = analytics_q.compute_visitor_and_session_hashes(
        salt=salt, now_utc=t1, client_ip="203.0.113.10", user_agent="Mozilla/5.0 Chrome/130.0", surface="share"
    )
    v1_same, s1_same = analytics_q.compute_visitor_and_session_hashes(
        salt=salt, now_utc=t1 + timedelta(minutes=5), client_ip="203.0.113.10", user_agent="Mozilla/5.0 Chrome/130.0", surface="share"
    )
    v2_nextday, _ = analytics_q.compute_visitor_and_session_hashes(
        salt=salt, now_utc=t2, client_ip="203.0.113.10", user_agent="Mozilla/5.0 Chrome/130.0", surface="share"
    )
    assert v1 == v1_same and s1 == s1_same
    assert v1 != v2_nextday
    assert "203.0.113.10" not in v1

    assert analytics_q.classify_user_agent("Mozilla/5.0 (compatible; Googlebot/2.1)")["is_bot"] is True
    assert analytics_q.classify_user_agent("curl/8.6.0")["is_bot"] is True
    assert analytics_q.classify_user_agent("Mirrormere-Android/5.0")["client_kind"] == "android"
    safari = analytics_q.classify_user_agent(
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"
    )
    assert safari == {
        "is_bot": False,
        "client_kind": "web",
        "device_type": "mobile",
        "browser": "Safari",
        "os": "iOS",
    }

    assert analytics_q.classify_client_network("127.0.0.1") == ("LOCAL", "Localhost")
    assert analytics_q.classify_client_network("100.88.12.5") == ("LAN", "Tailscale")
    assert analytics_q.classify_client_network("192.168.1.44") == ("LAN", "Home LAN")
    assert analytics_q.classify_client_network(
        "203.0.113.9", cf_country="US", cf_city="Pittsburgh", cf_region="PA"
    ) == ("US", "Pittsburgh, PA")

    assert analytics_q.normalize_referrer("https://t.co/abc123")[0] == "X (Twitter)"
    assert analytics_q.normalize_referrer("https://github.com/MattyGPT/mirrormere")[0] == "GitHub"
    assert (
        analytics_q.normalize_referrer(
            "https://mirrormere.app/about", own_hosts={"mirrormere.app"}
        )[0]
        == "Direct"
    )


def test_public_about_share_beacons_and_overview_pipeline(tmp_path: Path) -> None:
    db, _cfg, client, csrf, asset_id, link_id, token = _setup_app(tmp_path)
    human_ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    bot_ua = "Mozilla/5.0 (compatible; GPTBot/1.0; +https://openai.com/gptbot)"

    # 1. Public /about beacon works WITHOUT auth or CSRF
    r1 = client.post(
        "/api/public/beacon",
        json={
            "surface": "about",
            "event_type": "page_view",
            "path": "/about",
            "referrer": "https://github.com/MattyGPT/mirrormere",
            "screen_bucket": "desktop",
        },
        headers={"User-Agent": human_ua, "CF-IPCountry": "US", "CF-Region": "PA"},
    )
    assert r1.status_code == 204

    # Dwell engagement attaches to /about page_view
    r_dwell = client.post(
        "/api/public/beacon",
        json={"surface": "about", "event_type": "engagement", "path": "/about", "duration_ms": 42000},
        headers={"User-Agent": human_ua},
    )
    assert r_dwell.status_code == 204

    # Bot hit on /about is separated from human stats
    r_bot = client.post(
        "/api/public/beacon",
        json={"surface": "about", "event_type": "page_view", "path": "/about"},
        headers={"User-Agent": bot_ua},
    )
    assert r_bot.status_code == 204

    # 2. Share page beacon (human + dedup + lightbox + photo_download + zip_download + bot non-inflation)
    rb_human = client.post(
        f"/s/{token}/beacon",
        json={
            "event_type": "page_view",
            "referrer": "https://mail.google.com/mail/u/0/",
            "screen_bucket": "mobile",
        },
        headers={"User-Agent": human_ua, "CF-IPCountry": "CA"},
    )
    assert rb_human.status_code == 204

    # Duplicate page_view within 4s is deduped (prevents double-count on Homelab SSR + beacon)
    rb_dup = client.post(
        f"/s/{token}/beacon",
        json={"event_type": "page_view"},
        headers={"User-Agent": human_ua, "CF-IPCountry": "CA"},
    )
    assert rb_dup.status_code == 204

    # Bot beacon must NOT increment shared_links.view_count
    rb_bot = client.post(
        f"/s/{token}/beacon",
        headers={"User-Agent": bot_ua},
    )
    assert rb_bot.status_code == 204

    with db.read_conn() as rconn:
        vc = rconn.execute("SELECT view_count FROM shared_links WHERE id = ?", (link_id,)).fetchone()["view_count"]
    assert vc == 1

    # Lightbox open & downloads on share gallery
    assert (
        client.post(
            f"/s/{token}/beacon",
            json={"event_type": "lightbox_open", "asset_id": asset_id},
            headers={"User-Agent": human_ua},
        ).status_code
        == 204
    )
    assert (
        client.post(
            f"/s/{token}/beacon",
            json={"event_type": "photo_download", "asset_id": asset_id},
            headers={"User-Agent": human_ua},
        ).status_code
        == 204
    )
    assert (
        client.get(
            f"/s/{token}/download.zip",
            headers={"User-Agent": human_ua},
        ).status_code
        == 200
    )

    # 3. Authenticated Mirrormere SPA view_change beacon
    r_app = client.post(
        "/api/analytics/event",
        json={"event_type": "view_change", "path": "app:/timeline"},
        headers={CSRF_HEADER: csrf, "User-Agent": human_ua},
    )
    assert r_app.status_code == 204

    # 4. Overview query aggregates everything cleanly!
    ov = client.get("/api/analytics/overview?range=30d&surface=all&include_owner=true").json()
    assert ov["summary"]["views"] == 3  # /about + /s/autumn-horizons + app:/timeline
    assert ov["summary"]["downloads"] == 2  # 1 photo + 1 zip
    assert ov["summary"]["zip_downloads"] == 1
    assert ov["summary"]["photo_downloads"] == 1
    assert ov["summary"]["lightbox_opens"] == 1
    assert ov["summary"]["bot_hits"] == 2
    assert ov["summary"]["avg_duration_ms"] == 42000
    assert any(s["share_link_id"] == link_id and s["total_downloads"] == 2 for s in ov["top_shares"])
    assert any(p["asset_id"] == asset_id and p["lightbox_opens"] == 1 and p["downloads"] == 1 for p in ov["top_photos"])
    assert any(r["referrer"] == "GitHub" for r in ov["referrers"])
    assert any(r["referrer"] == "Gmail" for r in ov["referrers"])

    # 5. Batch shares summary & single-share drill-down
    sh_sum = client.get("/api/analytics/shares/summary?range=30d&include_owner=true").json()
    assert sh_sum["shares"][str(link_id)]["total_downloads"] == 2
    assert len(sh_sum["shares"][str(link_id)]["sparkline_14d"]) == 14

    single = client.get(f"/api/analytics/shares/{link_id}?range=30d&include_owner=true").json()
    assert single["selected_share"]["title"] == "Autumn Horizons"
    assert single["summary"]["views"] == 1
    assert single["summary"]["downloads"] == 2

    # 6. CSV export works and neutralizes spreadsheet formulas
    csv_resp = client.get("/api/analytics/export.csv?range=30d&include_owner=true")
    assert csv_resp.status_code == 200
    assert "occurred_at,surface,event_type" in csv_resp.text
    assert "Autumn Horizons" in csv_resp.text
    db.close()


def test_rollup_compaction_pruning_and_member_rbac(tmp_path: Path) -> None:
    db, _cfg, client, csrf, _asset_id, link_id, token = _setup_app(tmp_path)
    old_ts = datetime.now(UTC) - timedelta(days=120)
    with db.write_tx() as wconn:
        analytics_q.record_analytics_event(
            wconn,
            surface="share",
            event_type="page_view",
            path=f"/s/{token}",
            share_link_id=link_id,
            share_token=token,
            client_ip="198.51.100.5",
            user_agent="Mozilla/5.0 Firefox/130.0",
            now_utc=old_ts,
        )

    # Compact & prune older than 90 days -> moves into analytics_daily_rollups
    prune_resp = client.post("/api/analytics/prune", headers={CSRF_HEADER: csrf})
    assert prune_resp.status_code == 200
    pdata = prune_resp.json()
    assert pdata["raw_events_pruned"] == 1
    assert pdata["rollups_upserted"] == 1

    # Historical All-Time overview STILL includes the compacted rollup!
    all_ov = client.get("/api/analytics/overview?range=all&surface=share&include_owner=true").json()
    assert all_ov["summary"]["views"] == 1
    assert sum(pt["views"] for pt in all_ov["timeseries"]) == 1

    # Settings patch + reset confirmation guard
    assert client.delete("/api/analytics/events", headers={CSRF_HEADER: csrf}).status_code == 400
    patch_r = client.patch(
        "/api/analytics/settings",
        json={"retention_days": 180, "exclude_owner_default": True},
        headers={CSRF_HEADER: csrf},
    )
    assert patch_r.status_code == 200
    assert patch_r.json()["retention_days"] == 180

    # Non-admin member role: allowed POST /api/analytics/event, forbidden on GET /api/analytics/overview
    user = auth_core.create_user(
        db,
        username="family_member",
        password="StrongPassword!123",
        display_name="Family Member",
        role="member",
    )
    tok_info = auth_core.create_api_token(
        db,
        user_id=int(user["id"]),
        name="Member Device",
        scopes="full",
    )
    member_headers = {"Authorization": f"Bearer {tok_info['token']}"}
    assert (
        client.post(
            "/api/analytics/event",
            json={"event_type": "view_change", "path": "app:/folders"},
            headers=member_headers,
        ).status_code
        == 204
    )
    assert client.get("/api/analytics/overview", headers=member_headers).status_code == 403
    assert client.patch("/api/analytics/settings", json={"enabled": False}, headers=member_headers).status_code == 403
    db.close()
