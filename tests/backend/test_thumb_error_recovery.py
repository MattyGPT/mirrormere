"""Tests for resilient thumbnail decoding, clean permanent decode errors, and dead-letter bulk UX APIs."""

from __future__ import annotations

import io
import struct
import subprocess
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.libraries import create_library
from mirrormere.models import LibraryCreate
from mirrormere.worker.handlers.proxies import (
    PermanentDecodeError,
    _extract_video_poster_bytes,
    ensure_proxy,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.queue import run_worker_once


def _make_env(tmp_path: Path) -> tuple[BootstrapConfig, Database, Path]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)
    photos = tmp_path / "photos"
    photos.mkdir()
    return cfg, db, photos


def _make_sample_jpeg_bytes(size: tuple[int, int] = (240, 180)) -> bytes:
    """Create a rich synthetic RGB JPEG (high contrast gradient) for decode fidelity assertions."""
    h, w = size[1], size[0]
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = np.linspace(30, 230, w, dtype=np.uint8)[None, :]
    arr[:, :, 1] = np.linspace(40, 210, h, dtype=np.uint8)[:, None]
    arr[:, :, 2] = 120
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_apple_cgbi_png_bytes(width: int = 16, height: int = 16) -> bytes:
    """Build a synthetic Apple CgBI PNG (raw deflate + premultiplied BGRA) with RGB=(200, 120, 40)."""
    # CgBI stores BGRA bytes per pixel: B=40, G=120, R=200, A=255
    row = b"\x00" + bytes([40, 120, 200, 255]) * width
    raw_scanlines = row * height
    compressor = zlib.compressobj(level=6, wbits=-15)
    raw_idat = compressor.compress(raw_scanlines) + compressor.flush()
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    cgbi = b"\x30\x00\x20\x06"

    out = bytearray(b"\x89PNG\r\n\x1a\n")
    for ctype, cdata in (
        (b"CgBI", cgbi),
        (b"IHDR", ihdr),
        (b"IDAT", raw_idat),
        (b"IEND", b""),
    ):
        crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        out += struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)
    return bytes(out)


def _ingest_and_get_asset_id(db: Database, photos_dir: Path, filename: str) -> int:
    with db.write_tx() as conn:
        lib = create_library(conn, LibraryCreate(name="TestLib", root_path=str(photos_dir)))
    reconcile_library(db, lib.id)
    with db.read_conn() as conn:
        row = conn.execute("SELECT id FROM assets WHERE filename = ?", (filename,)).fetchone()
        assert row is not None
        return int(row["id"])


def test_corrupt_jpeg_missing_dqt_marker_prefix_recovers_full_thumbnail(tmp_path: Path) -> None:
    """A JPEG with a zeroed 0xFF byte before its DQT marker recovers cleanly instead of failing lazily."""
    cfg, db, photos = _make_env(tmp_path)
    try:
        valid_jpg = _make_sample_jpeg_bytes((320, 240))
        dqt_pos = valid_jpg.find(b"\xff\xdb")
        assert dqt_pos > 2
        corrupted = bytearray(valid_jpg)
        corrupted[dqt_pos] = 0x00  # Reproduce 69 extraneous bytes / Quantization table 0x00 undefined

        img_path = photos / "sample_corrupt_dqt.jpg"
        img_path.write_bytes(bytes(corrupted))
        original_bytes = img_path.read_bytes()

        aid = _ingest_and_get_asset_id(db, photos, "sample_corrupt_dqt.jpg")
        proxy_path = ensure_proxy(db, cfg, aid, "micro_320")

        assert proxy_path.is_file() and proxy_path.stat().st_size > 200
        # Source file must remain untouched (strictly read-only)
        assert img_path.read_bytes() == original_bytes
        with Image.open(proxy_path) as out_im:
            assert out_im.size == (320, 240)
            arr = np.asarray(out_im.convert("RGB"), dtype=np.float32)
            # Verify real pixel content (not blank black)
            assert arr.std() > 25.0
    finally:
        db.close()


def test_truncated_jpeg_recovers_via_fallback(tmp_path: Path) -> None:
    """A truncated JPEG missing its tail/EOI produces a valid WebP thumbnail instead of dead-lettering."""
    cfg, db, photos = _make_env(tmp_path)
    try:
        valid_jpg = _make_sample_jpeg_bytes((320, 240))
        truncated = valid_jpg[: int(len(valid_jpg) * 0.72)]
        img_path = photos / "sample_truncated.jpg"
        img_path.write_bytes(truncated)

        aid = _ingest_and_get_asset_id(db, photos, "sample_truncated.jpg")
        proxy_path = ensure_proxy(db, cfg, aid, "micro_320")

        assert proxy_path.is_file() and proxy_path.stat().st_size > 100
        with Image.open(proxy_path) as out_im:
            assert out_im.size == (320, 240)
            arr = np.asarray(out_im.convert("RGB"), dtype=np.float32)
            assert arr.mean() > 10.0
    finally:
        db.close()


def test_apple_cgbi_png_recovers_pixel_accurately(tmp_path: Path) -> None:
    """An Apple CgBI crushed PNG un-crushes cleanly with swapped BGRA->RGBA channels."""
    cfg, db, photos = _make_env(tmp_path)
    try:
        img_path = photos / "sample_cgbi_icon.png"
        img_path.write_bytes(_make_apple_cgbi_png_bytes(16, 16))

        aid = _ingest_and_get_asset_id(db, photos, "sample_cgbi_icon.png")
        proxy_path = ensure_proxy(db, cfg, aid, "micro_320")

        assert proxy_path.is_file() and proxy_path.stat().st_size > 20
        with Image.open(proxy_path) as out_im:
            assert out_im.size == (16, 16)
            r, g, b = out_im.convert("RGB").getpixel((8, 8))
            # Original RGB was (200, 120, 40); allow slight WebP compression variance
            assert r > 170 and 95 < g < 145 and b < 70
    finally:
        db.close()


def test_unreadable_files_fail_permanently_with_clean_messages(tmp_path: Path) -> None:
    """Empty, all-null, null-header, and HTML files dead-letter in 1 attempt with clean messages."""
    cfg, db, photos = _make_env(tmp_path)
    try:
        (photos / "empty.jpg").write_bytes(b"")
        (photos / "all_zeros.jpg").write_bytes(b"\x00" * 4096)
        (photos / "null_header.jpg").write_bytes(b"\x00" * 2048 + b"\x12\x34\x56\x78" * 512)
        (photos / "not_an_image.jpg").write_bytes(b"<!DOCTYPE html><html><body>404 Not Found</body></html>")

        with db.write_tx() as conn:
            lib = create_library(conn, LibraryCreate(name="CorruptLib", root_path=str(photos)))
        reconcile_library(db, lib.id)

        with db.write_tx() as conn:
            assets = conn.execute("SELECT id, filename FROM assets ORDER BY filename").fetchall()
            for row in assets:
                enqueue_job(
                    conn,
                    lane="thumbs",
                    job_type="thumb_gen",
                    dedupe_key=f"thumb_gen:{row['id']}",
                    asset_id=int(row["id"]),
                    priority=10,
                )

        processed = run_worker_once(db, cfg, lanes=("thumbs",), max_jobs=20)
        assert processed == 4

        with db.read_conn() as conn:
            jobs = conn.execute(
                """
                SELECT j.status, j.attempts, j.error_code, j.last_error, a.filename
                FROM jobs j
                JOIN assets a ON a.id = j.asset_id
                WHERE j.job_type = 'thumb_gen'
                ORDER BY a.filename
                """
            ).fetchall()

        by_name = {str(r["filename"]): dict(r) for r in jobs}
        assert set(by_name) == {"all_zeros.jpg", "empty.jpg", "not_an_image.jpg", "null_header.jpg"}

        for fname, rec in by_name.items():
            assert rec["status"] == "dead_letter", f"{fname} should dead-letter immediately"
            assert rec["attempts"] == 1, f"{fname} should not burn 5 retries"
            assert rec["error_code"] == "DECODE_ERROR"
            err = str(rec["last_error"] or "")
            assert fname in err
            assert "_io.BufferedReader" not in err
            assert str(tmp_path) not in err

        assert "0 bytes" in by_name["empty.jpg"]["last_error"]
        assert "all null bytes" in by_name["all_zeros.jpg"]["last_error"]
        assert "null-filled header" in by_name["null_header.jpg"]["last_error"]
        assert "text/HTML" in by_name["not_an_image.jpg"]["last_error"]
    finally:
        db.close()


def test_video_without_video_stream_fails_permanently_with_clean_message(tmp_path: Path) -> None:
    """A metadata-only MOV container with no video stream raises PermanentDecodeError cleanly."""
    mov_path = tmp_path / "metadata_only_stub.mov"
    mov_path.write_bytes(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 3800)

    fake_proc = subprocess.CompletedProcess(
        args=["ffmpeg"],
        returncode=1,
        stdout=b"",
        stderr=b"[out#0/image2pipe @ 0x1] Output file does not contain any stream\nError opening output files: Invalid argument\n",
    )
    with patch("mirrormere.worker.handlers.proxies.shutil.which", return_value="/usr/bin/ffmpeg"), patch(
        "mirrormere.worker.handlers.proxies.subprocess.run", return_value=fake_proc
    ):
        try:
            _extract_video_poster_bytes(mov_path, duration_ms=1)
        except PermanentDecodeError as exc:
            assert exc.error_code == "DECODE_ERROR"
            msg = str(exc)
            assert "no decodable video stream" in msg
            assert "metadata_only_stub.mov" in msg
            assert str(tmp_path) not in msg
        else:
            raise AssertionError("Expected PermanentDecodeError for streamless video")


def test_dead_letter_api_includes_asset_filename_and_bulk_retry_dismiss(tmp_path: Path) -> None:
    """GET /dead-letter joins asset_filename/rel_path, and bulk retry-all / dismiss-all work with CSRF."""
    cfg, db, photos = _make_env(tmp_path)
    sub = photos / "2024" / "Trip"
    sub.mkdir(parents=True)
    (sub / "broken_shot.jpg").write_bytes(b"\x00" * 128)
    aid = _ingest_and_get_asset_id(db, photos, "broken_shot.jpg")

    with db.write_tx() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                lane, job_type, priority, asset_id, dedupe_key,
                payload_json, status, attempts, max_attempts, error_code, last_error
            )
            VALUES
                ('thumbs', 'thumb_gen', 10, ?, 'dl:asset_job', '{}', 'dead_letter', 1, 5,
                 'DECODE_ERROR', 'Corrupt image file (all null bytes, 128 bytes): broken_shot.jpg'),
                ('ingest_fast', 'scan_dir', 20, NULL, 'dl:scan_job', '{}', 'dead_letter', 5, 5,
                 'HANDLER_ERROR', 'Simulated directory error')
            """,
            (aid,),
        )

    app = create_app(
        config=cfg,
        db=db,
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
    )
    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. GET /api/pipeline/dead-letter returns asset_filename & asset_rel_path
            resp = client.get("/api/pipeline/dead-letter?limit=50")
            assert resp.status_code == 200
            items = resp.json()["items"]
            assert len(items) == 2
            by_type = {item["job_type"]: item for item in items}
            assert by_type["thumb_gen"]["asset_filename"] == "broken_shot.jpg"
            assert by_type["thumb_gen"]["asset_rel_path"] == "2024/Trip/broken_shot.jpg"
            assert by_type["scan_dir"]["asset_filename"] is None
            assert by_type["scan_dir"]["asset_rel_path"] is None

            # 2. Bulk retry-all requires CSRF and re-queues all dead-letter jobs
            assert client.post("/api/pipeline/dead-letter/retry-all").status_code == 403
            retry_all = client.post("/api/pipeline/dead-letter/retry-all", headers=headers)
            assert retry_all.status_code == 200
            assert retry_all.json() == {"ok": True, "count": 2}
            assert client.get("/api/pipeline/dead-letter").json()["items"] == []

            with db.read_conn() as conn:
                queued_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE dedupe_key IN ('dl:asset_job', 'dl:scan_job') AND status = 'queued' AND attempts = 0"
                    ).fetchone()[0]
                )
                assert queued_cnt == 2

            # 3. Re-dead-letter both jobs and verify bulk dismiss-all cancels them
            with db.write_tx() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'dead_letter' WHERE dedupe_key IN ('dl:asset_job', 'dl:scan_job')"
                )

            assert client.post("/api/pipeline/dead-letter/dismiss-all").status_code == 403
            dismiss_all = client.post("/api/pipeline/dead-letter/dismiss-all", headers=headers)
            assert dismiss_all.status_code == 200
            assert dismiss_all.json() == {"ok": True, "count": 2}
            assert client.get("/api/pipeline/dead-letter").json()["items"] == []

            with db.read_conn() as conn:
                cancelled_cnt = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE dedupe_key IN ('dl:asset_job', 'dl:scan_job') AND status = 'cancelled'"
                    ).fetchone()[0]
                )
                assert cancelled_cnt == 2
    finally:
        db.close()
