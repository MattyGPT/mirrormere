"""Milestone 1 End-to-End Integration Verification for Mirrormere.

Exercises the complete stack against an isolated, strictly read-only (`chmod -R a-w`)
temporary photo fixture directory (NEVER touching ~/photos):
- Synthetic JPEG (real EXIF + GPS via exiftool), PNG, synthetic MOV (via ffmpeg),
  Apple Live Photo pair (.jpg + .mov), and clutter (.sync/, .dtrash/, .aae, .DS_Store)
- Synthetic offline GeoNames DB built via scripts/build-geonames.py --from-local-dir
  (with --enrich-landmarks enabled by default)
- Scanner + Worker + FastAPI server + built React SPA + live Omarchy theme tokens
- Immutable WebP proxy serving & HTTP 206 Partial Content Range video streaming
- WorkerSupervisor settings_version live hot-reload without restart
- Headless CLI (`mirrormere status --json`, `mirrormere offline on/off`)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig, get_repo_root
from mirrormere.db.connection import Database
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import WorkerSupervisor


def _make_image(path: Path, size: tuple[int, int], color: tuple[int, int, int], fmt: str) -> None:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=(240, 240, 240), width=4)
    img.save(path, format=fmt)


def _make_mov(path: Path, duration_s: float = 1.0) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg is required for M1 E2E video fixture")
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration_s}:size=320x240:rate=15",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(path),
        ],
        check=True,
    )


def _write_exif_gps(path: Path) -> None:
    exiftool = shutil.which("exiftool")
    if not exiftool:
        pytest.skip("exiftool is required for M1 E2E EXIF/GPS fixture")
    subprocess.run(
        [
            exiftool,
            "-overwrite_original",
            "-q",
            "-Make=Sony",
            "-Model=ILCE-7M4",
            "-LensModel=FE 35mm F1.4 GM",
            "-FocalLength=35",
            "-FNumber=2.0",
            "-ExposureTime=1/250",
            "-ISO=400",
            "-DateTimeOriginal=2025:06:15 18:30:00",
            "-GPSLatitude=48.137154",
            "-GPSLatitudeRef=N",
            "-GPSLongitude=11.576124",
            "-GPSLongitudeRef=E",
            str(path),
        ],
        check=True,
    )


def _build_synthetic_geonames(local_tsv_dir: Path, output_db: Path) -> None:
    local_tsv_dir.mkdir(parents=True, exist_ok=True)
    # countryInfo.txt: iso2(0), iso3(1), iso_num(2), fips(3), name(4), capital(5), area(6), pop(7), continent(8)
    (local_tsv_dir / "countryInfo.txt").write_text(
        "# comment\n"
        "DE\tDEU\t276\tGM\tGermany\tBerlin\t357021\t83000000\tEU\n"
        "US\tUSA\t840\tUS\tUnited States\tWashington\t9629091\t331000000\tNA\n",
        encoding="utf-8",
    )
    (local_tsv_dir / "admin1CodesASCII.txt").write_text(
        "DE.02\tBavaria\tBavaria\t2951839\n"
        "US.CA\tCalifornia\tCalifornia\t5332921\n",
        encoding="utf-8",
    )
    (local_tsv_dir / "admin2Codes.txt").write_text(
        "DE.02.091\tUpper Bavaria\tUpper Bavaria\t2861322\n",
        encoding="utf-8",
    )
    # cities500.txt (19 columns)
    (local_tsv_dir / "cities500.txt").write_text(
        "2867714\tMunich\tMunich\tMünchen\t48.13743\t11.57549\tP\tPPLA\tDE\t\t02\t091\t\t\t1488202\t519\t524\tEurope/Berlin\t2025-01-01\n",
        encoding="utf-8",
    )
    # DE.txt for --enrich-landmarks (default enabled): Marienplatz landmark right next to GPS
    (local_tsv_dir / "DE.txt").write_text(
        "6943916\tMarienplatz\tMarienplatz\t\t48.13720\t11.57555\tS\tMNMT\tDE\t\t02\t091\t\t\t0\t519\t524\tEurope/Berlin\t2025-01-01\n",
        encoding="utf-8",
    )

    script = get_repo_root() / "scripts" / "build-geonames.py"
    subprocess.run(
        [
            sys.executable,
            str(script),
            "--from-local-dir",
            str(local_tsv_dir),
            "--output",
            str(output_db),
            "--landmark-countries",
            "DE",
        ],
        check=True,
    )


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    snap: dict[str, tuple[int, int, str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            st = p.stat()
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, digest)
    return snap


def _chmod_recursive(root: Path, *, writable: bool) -> None:
    entries: list[Path] = [root]
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            entries.append(Path(dirpath) / d)
        for f in filenames:
            entries.append(Path(dirpath) / f)

    # Set files before dirs when removing write, dirs before files when restoring write
    if writable:
        for p in entries:
            mode = p.stat().st_mode
            if p.is_dir():
                os.chmod(p, mode | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRUSR)
            else:
                os.chmod(p, mode | stat.S_IWUSR | stat.S_IRUSR)
    else:
        for p in reversed(entries):
            mode = p.stat().st_mode
            os.chmod(p, mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def test_m1_end_to_end_live_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Full M1 E2E proof: read-only fixtures -> GeoNames -> Worker -> API -> SPA -> CLI."""
    fixture_lib = tmp_path / "ro_photo_library"
    (fixture_lib / "2025").mkdir(parents=True)
    (fixture_lib / ".sync").mkdir()
    (fixture_lib / ".dtrash").mkdir()

    # 1. Build synthetic photo/video/Live Photo/clutter fixtures
    gps_jpg = fixture_lib / "2025" / "munich_gps.jpg"
    _make_image(gps_jpg, (1280, 960), (45, 95, 160), "JPEG")
    _write_exif_gps(gps_jpg)

    sample_png = fixture_lib / "2025" / "graphic.png"
    _make_image(sample_png, (800, 600), (160, 75, 95), "PNG")

    standalone_mov = fixture_lib / "2025" / "clip_standalone.mov"
    _make_mov(standalone_mov, duration_s=1.2)

    live_jpg = fixture_lib / "2025" / "IMG_LIVE_0001.jpg"
    live_mov = fixture_lib / "2025" / "IMG_LIVE_0001.mov"
    _make_image(live_jpg, (1000, 750), (65, 145, 95), "JPEG")
    _make_mov(live_mov, duration_s=1.0)

    # Clutter files that MUST be ignored by scanner
    _make_image(fixture_lib / ".sync" / "junk.jpg", (200, 200), (10, 10, 10), "JPEG")
    _make_image(fixture_lib / ".dtrash" / "deleted.jpg", (200, 200), (20, 20, 20), "JPEG")
    (fixture_lib / "2025" / "IMG_LIVE_0001.aae").write_text("<plist>edit</plist>", encoding="utf-8")
    (fixture_lib / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")

    before_snapshot = _snapshot_tree(fixture_lib)
    _chmod_recursive(fixture_lib, writable=False)

    try:
        # 2. Isolated app directories + synthetic GeoNames DB (with landmarks)
        data_dir = tmp_path / "data"
        cache_dir = tmp_path / "cache"
        config_dir = tmp_path / "config"
        cfg = BootstrapConfig(
            data_dir=data_dir,
            cache_dir=cache_dir,
            config_dir=config_dir,
        )
        cfg.ensure_directories()
        _build_synthetic_geonames(tmp_path / "geonames_tsv", cfg.geonames_db_path)

        db = Database(cfg.catalog_db_path)
        db.migrate(backups_dir=cfg.backups_dir)

        spa_dist = get_repo_root() / "frontend" / "dist"
        assert (spa_dist / "index.html").is_file(), "frontend/dist/index.html must be built first"

        app = create_app(
            config=cfg,
            db=db,
            static_dir=spa_dist,
            enable_theme_watcher=False,
            allow_hyprctl=False,
            use_keyring=False,
            probe_llama_in_status=False,
        )

        with TestClient(app) as client:
            # 3. Verify GET / serves built React SPA
            spa_resp = client.get("/")
            assert spa_resp.status_code == 200
            assert "text/html" in spa_resp.headers["content-type"]
            assert "Mirrormere" in spa_resp.text

            # 4. Verify GET /api/bootstrap returns live theme tokens + CSRF token
            boot_resp = client.get("/api/bootstrap")
            assert boot_resp.status_code == 200
            boot = boot_resp.json()
            assert boot["app_name"] == "Mirrormere"
            csrf = boot["csrf_token"]
            assert len(csrf) >= 20
            assert boot["theme"]["tokens"]["bg"].startswith("#")
            assert boot["theme"]["tokens"]["accent"].startswith("#")
            headers = {CSRF_HEADER: csrf}

            # Verify GeoNames status reports installed + landmarks
            geo_resp = client.get("/api/settings/geonames/status")
            assert geo_resp.status_code == 200
            geo_data = geo_resp.json()
            assert geo_data["installed"] is True
            assert geo_data["has_landmarks"] is True
            assert geo_data["place_count"] >= 2

            # 5. Verify CSRF enforcement on mutations
            no_csrf = client.post(
                "/api/libraries",
                json={"name": "RO Fixture", "root_path": str(fixture_lib)},
            )
            assert no_csrf.status_code == 403

            # 6. Register read-only library via API
            lib_resp = client.post(
                "/api/libraries",
                json={"name": "RO Fixture", "root_path": str(fixture_lib)},
                headers=headers,
            )
            assert lib_resp.status_code == 201
            lib = lib_resp.json()
            assert lib["is_read_only"] is True

            # 7. Run scanner + worker lanes (ingest_fast, thumbs) end-to-end
            processed = run_worker_once(
                db,
                cfg,
                lanes=("ui_urgent", "ingest_fast", "thumbs"),
                max_jobs=200,
                geonames_db_path=cfg.geonames_db_path,
            )
            assert processed >= 4

            # 8. Verify GET /api/assets excludes clutter and stacks Live Photo .mov behind .jpg
            assets_resp = client.get("/api/assets")
            assert assets_resp.status_code == 200
            assets_payload = assets_resp.json()
            filenames = {item["filename"] for item in assets_payload["items"]}
            assert filenames == {
                "munich_gps.jpg",
                "graphic.png",
                "clip_standalone.mov",
                "IMG_LIVE_0001.jpg",
            }
            assert assets_payload["total_count"] == 4

            by_name = {item["filename"]: item for item in assets_payload["items"]}
            assert by_name["IMG_LIVE_0001.jpg"]["has_live_photo"] is True
            assert by_name["clip_standalone.mov"]["media_type"] == "video"

            # 9. Verify GET /api/assets/{id} for GPS JPEG has EXIF + GeoNames hierarchy + landmark
            gps_id = by_name["munich_gps.jpg"]["id"]
            detail_resp = client.get(f"/api/assets/{gps_id}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert detail["metadata"]["camera_make"] == "Sony"
            assert detail["metadata"]["camera_model"] == "ILCE-7M4"
            assert detail["metadata"]["lens_model"] == "FE 35mm F1.4 GM"
            assert detail["metadata"]["iso"] == 400
            assert detail["metadata"]["gps_lat"] == pytest.approx(48.137154, abs=1e-4)
            assert detail["metadata"]["gps_lon"] == pytest.approx(11.576124, abs=1e-4)

            assert detail["location"] is not None
            assert detail["location"]["source"] == "exif_gps"
            assert detail["location"]["country"] == "Germany"
            assert detail["location"]["region"] == "Bavaria"
            assert detail["location"]["city"] == "Munich"
            assert detail["location"]["locality"] == "Marienplatz"

            # Verify Live Photo detail exposes live_video_url
            live_id = by_name["IMG_LIVE_0001.jpg"]["id"]
            live_detail = client.get(f"/api/assets/{live_id}").json()
            assert live_detail["live_video_url"] is not None
            assert live_detail["live_video_url"].startswith("/media/original/")

            # 10. Verify GET /media/proxy/{id}/grid_640 returns private WebP
            proxy_resp = client.get(f"/media/proxy/{gps_id}/grid_640")
            assert proxy_resp.status_code == 200
            assert proxy_resp.headers["content-type"] == "image/webp"
            assert "private" in proxy_resp.headers["cache-control"]
            assert "public" not in proxy_resp.headers["cache-control"]
            assert proxy_resp.content[:4] == b"RIFF"
            assert proxy_resp.content[8:12] == b"WEBP"

            # Also verify video poster proxy works
            vid_id = by_name["clip_standalone.mov"]["id"]
            vid_proxy = client.get(f"/media/proxy/{vid_id}/grid_640")
            assert vid_proxy.status_code == 200
            assert vid_proxy.content[:4] == b"RIFF"

            # 11. Verify GET /media/original/{video_id} supports 206 Partial Content Range
            raw_video_bytes = standalone_mov.read_bytes()
            range_resp = client.get(
                f"/media/original/{vid_id}",
                headers={"Range": "bytes=0-1023"},
            )
            assert range_resp.status_code == 206
            assert range_resp.headers["accept-ranges"] == "bytes"
            assert range_resp.headers["content-range"] == f"bytes 0-1023/{len(raw_video_bytes)}"
            assert range_resp.content == raw_video_bytes[:1024]

            # 12. Verify PATCH /api/assets/{id} updates rating/flag/caption
            patch_resp = client.patch(
                f"/api/assets/{gps_id}",
                json={"rating": 5, "flag": "pick", "user_caption": "Marienplatz golden hour"},
                headers=headers,
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["rating"] == 5
            assert patch_resp.json()["flag"] == "pick"
            assert patch_resp.json()["user_caption"] == "Marienplatz golden hour"

            # 13. Verify PATCH /api/settings + WorkerSupervisor live hot-reload (<2s, no restart)
            sup = WorkerSupervisor(
                db,
                cfg,
                lanes=("ui_urgent", "ingest_fast"),
                poll_interval_s=0.1,
                settings_poll_s=0.15,
                enable_watchers=False,
                apply_nice=False,
                exiftool_pool_size=1,
            )
            sup.start()
            try:
                old_ver = sup.runtime_config.settings_version
                sp = client.patch(
                    "/api/settings",
                    json={
                        "updates": {
                            "llama_base_url": "http://127.0.0.1:19999",
                            "proxy_cache_max_gib": "45",
                        }
                    },
                    headers=headers,
                )
                assert sp.status_code == 200
                new_ver = sp.json()["settings_version"]
                assert new_ver > old_ver

                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and sup.runtime_config.settings_version < new_ver:
                    time.sleep(0.05)
                assert sup.runtime_config.settings_version == new_ver
                assert sup.runtime_config.llama_base_url == "http://127.0.0.1:19999"
                assert sup.runtime_config.proxy_cache_max_gib == pytest.approx(45.0)
            finally:
                sup.stop(timeout=5.0)

        # 14. Verify CLI commands (`mirrormere status --json`, `mirrormere offline on/off`)
        monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(data_dir))
        monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cache_dir))
        monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(config_dir))
        runner = CliRunner()

        status_res = runner.invoke(cli_app, ["status", "--json"])
        assert status_res.exit_code == 0, status_res.output
        status_json = json.loads(status_res.output)
        assert status_json["offline_mode"] is False
        assert status_json["total_assets"] == 4
        assert status_json["geonames"]["installed"] is True
        assert status_json["geonames"]["has_landmarks"] is True

        off_on = runner.invoke(cli_app, ["offline", "on"])
        assert off_on.exit_code == 0, off_on.output
        status_on = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
        assert status_on["offline_mode"] is True

        off_off = runner.invoke(cli_app, ["offline", "off"])
        assert off_off.exit_code == 0, off_off.output
        status_off = json.loads(runner.invoke(cli_app, ["status", "--json"]).output)
        assert status_off["offline_mode"] is False

        db.close()

        # 15. Strict immutability assertion: ZERO writes, extra files, or mtime/SHA changes!
        after_snapshot = _snapshot_tree(fixture_lib)
        assert after_snapshot == before_snapshot
    finally:
        _chmod_recursive(fixture_lib, writable=True)
