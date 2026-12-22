"""Comprehensive synthetic tests for Milestone 3 worker features:
Lean CPU-only ONNXFaceEngine config, quality/pose gating, 160x160 face crops,
deterministic Chinese Whispers clustering with same-photo exclusion, and negative constraints.

Zero access to ~/photos: all tests use temporary synthetic fixtures in pytest tmp_path.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import faces as faces_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import LibraryCreate
from mirrormere.worker.handlers.faces import (
    ARCFACE_REF_LMK_112,
    FACE_CROP_SIZE,
    DetectedFace,
    ONNXFaceEngine,
    align_face_112,
    build_cpu_session_options,
    ensure_face_crop,
    estimate_similarity_transform,
    evaluate_face_quality,
    process_face_detect,
    run_face_clustering,
)
from mirrormere.worker.handlers.scanner import reconcile_library
from mirrormere.worker.queue import run_worker_once
from mirrormere.worker.supervisor import SUPERVISOR_DEFAULT_LANES, WorkerSupervisor

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_env(tmp_path: Path) -> tuple[Database, BootstrapConfig]:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    db = Database(cfg.catalog_db_path)
    res = db.migrate()
    assert 3 in res.applied_versions
    return db, cfg


def _unit_vec(seed: int, noise_scale: float = 0.0, base: np.ndarray | None = None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(512).astype(np.float32)
    noise /= np.linalg.norm(noise)
    v = noise if base is None else base.astype(np.float32) + noise * float(noise_scale)
    return (v / np.linalg.norm(v)).astype(np.float32)


def _frontal_landmarks(bx: float, by: float, bw: float, bh: float) -> list[list[float]]:
    return [
        [bx + bw * 0.30, by + bh * 0.38],  # left eye
        [bx + bw * 0.70, by + bh * 0.38],  # right eye
        [bx + bw * 0.50, by + bh * 0.58],  # nose centered between eyes
        [bx + bw * 0.35, by + bh * 0.78],  # left mouth
        [bx + bw * 0.65, by + bh * 0.78],  # right mouth
    ]


def _make_textured_photo(
    path: Path,
    *,
    size: tuple[int, int] = (640, 480),
    blur_radius: float = 0.0,
    seed: int = 1,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=(40, 55, 75))
    draw = ImageDraw.Draw(img)
    # High-contrast textured grid so face crops have crisp Laplacian sharpness unless blurred
    step = 16
    for y in range(0, size[1], step):
        for x in range(0, size[0], step):
            if ((x // step) + (y // step) + seed) % 2 == 0:
                draw.rectangle([x, y, x + 10, y + 10], fill=(220, 195, 165))
    draw.ellipse([160, 80, 440, 360], outline=(255, 255, 255), width=4)
    if blur_radius > 0.0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    img.save(path, format="JPEG", quality=92)
    return path


class _FakeFaceEngine:
    """Injectable deterministic offline FaceEngine keyed by call sequence or image shape."""

    model_id = "test/fake_arcface"

    def __init__(self, detections_by_call: list[list[DetectedFace]]) -> None:
        self._detections = detections_by_call
        self.calls = 0

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
        _ = rgb_image
        idx = min(self.calls, len(self._detections) - 1)
        self.calls += 1
        return list(self._detections[idx])


def _chmod_tree(root: Path, *, writable: bool) -> None:
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root, topdown=writable):
        p_dir = Path(dirpath)
        if writable:
            p_dir.chmod(0o755)
            for fn in filenames:
                (p_dir / fn).chmod(0o644)
        else:
            for fn in filenames:
                (p_dir / fn).chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            p_dir.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


# ---------------------------------------------------------------------------
# Test 1: Quality, Size, Sharpness & Pose Gating
# ---------------------------------------------------------------------------


def test_face_quality_size_sharpness_and_pose_gating(tmp_path: Path) -> None:
    sharp_path = _make_textured_photo(tmp_path / "sharp.jpg", size=(640, 480))
    blurry_path = _make_textured_photo(tmp_path / "blurry.jpg", size=(640, 480), blur_radius=12.0)

    sharp_rgb = np.asarray(Image.open(sharp_path).convert("RGB"), dtype=np.uint8)
    blurry_rgb = np.asarray(Image.open(blurry_path).convert("RGB"), dtype=np.uint8)
    emb = _unit_vec(1)

    # 1. Sharp frontal >= 40px face -> eligible
    good_face = DetectedFace(
        bbox_x=0.25,
        bbox_y=0.20,
        bbox_w=0.25,  # 160 px
        bbox_h=0.33,  # 158 px
        landmarks_5pt=_frontal_landmarks(0.25, 0.20, 0.25, 0.33),
        det_score=0.95,
        embedding_f32=emb,
    )
    q_good = evaluate_face_quality(sharp_rgb, good_face)
    assert q_good["cluster_eligible"] is True
    assert q_good["face_pixel_size"] >= 150
    assert q_good["quality_score"] >= 0.80

    # 2. Tiny face (< 40px) -> ineligible
    tiny_face = DetectedFace(
        bbox_x=0.10,
        bbox_y=0.10,
        bbox_w=0.04,  # 25.6 px
        bbox_h=0.05,  # 24 px
        landmarks_5pt=_frontal_landmarks(0.10, 0.10, 0.04, 0.05),
        det_score=0.92,
        embedding_f32=emb,
    )
    q_tiny = evaluate_face_quality(sharp_rgb, tiny_face)
    assert q_tiny["cluster_eligible"] is False
    assert q_tiny["face_pixel_size"] < 40

    # 3. Severely blurred face -> ineligible
    q_blur = evaluate_face_quality(blurry_rgb, good_face)
    assert q_blur["cluster_eligible"] is False
    assert q_blur["sharpness_var"] < 15.0

    # 4. Extreme side profile (nose outside eye span) -> ineligible
    profile_lmk = [
        [0.30, 0.32],  # left eye
        [0.42, 0.32],  # right eye
        [0.46, 0.40],  # nose past right eye -> extreme profile
        [0.36, 0.48],
        [0.43, 0.48],
    ]
    profile_face = DetectedFace(
        bbox_x=0.25,
        bbox_y=0.20,
        bbox_w=0.25,
        bbox_h=0.33,
        landmarks_5pt=profile_lmk,
        det_score=0.90,
        embedding_f32=emb,
    )
    q_profile = evaluate_face_quality(sharp_rgb, profile_face)
    assert q_profile["cluster_eligible"] is False

    # 5. Low det_score (< 0.60) -> ineligible
    low_det = DetectedFace(
        bbox_x=0.25,
        bbox_y=0.20,
        bbox_w=0.25,
        bbox_h=0.33,
        landmarks_5pt=_frontal_landmarks(0.25, 0.20, 0.25, 0.33),
        det_score=0.52,
        embedding_f32=emb,
    )
    q_low = evaluate_face_quality(sharp_rgb, low_det)
    assert q_low["cluster_eligible"] is False


# ---------------------------------------------------------------------------
# Test 2: 160x160 Face Crop Generation & Strict Immutability
# ---------------------------------------------------------------------------


def test_face_crop_160x160_webp_and_readonly_immutability(tmp_path: Path) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "ro_faces"
    photo = _make_textured_photo(lib_root / "portrait.jpg", size=(640, 480), seed=3)
    before = (photo.stat().st_size, photo.stat().st_mtime_ns)
    _chmod_tree(lib_root, writable=False)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="ROFaces", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aid = int(rconn.execute("SELECT id FROM assets LIMIT 1").fetchone()[0])

        with db.write_tx() as wconn:
            fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=aid,
                bbox_x=0.25,
                bbox_y=0.18,
                bbox_w=0.30,
                bbox_h=0.40,
                landmarks_5pt=_frontal_landmarks(0.25, 0.18, 0.30, 0.40),
                det_score=0.96,
                quality_score=0.92,
                embedding_f32=_unit_vec(7).tobytes(),
                cluster_eligible=True,
                face_pixel_size=192,
            )

        crop_path = ensure_face_crop(db, cfg, fid)
        assert crop_path.is_file()
        assert crop_path.suffix == ".webp"
        assert str(crop_path).startswith(str(cfg.cache_dir / "faces"))

        with Image.open(crop_path) as crop_img:
            assert crop_img.size == (FACE_CROP_SIZE, FACE_CROP_SIZE)
            assert crop_img.format == "WEBP"

        with db.read_conn() as rconn:
            rel = rconn.execute(
                "SELECT face_crop_rel_path FROM face_detections WHERE id = ?",
                (fid,),
            ).fetchone()[0]
            assert rel == f"faces/{fid % 256:02x}/{fid}.webp"

        # Source directory strictly untouched
        assert (photo.stat().st_size, photo.stat().st_mtime_ns) == before
        assert list(lib_root.iterdir()) == [photo]
    finally:
        _chmod_tree(lib_root, writable=True)
        db.close()


# ---------------------------------------------------------------------------
# Test 3: ONNXFaceEngine CPU-Only Config (0 MiB VRAM) & Umeyama Alignment
# ---------------------------------------------------------------------------


def test_onnx_face_engine_strict_cpu_config_and_umeyama_alignment(tmp_path: Path) -> None:
    opts, providers = build_cpu_session_options(intra_op_threads=4)
    assert opts.intra_op_num_threads == 4
    assert opts.inter_op_num_threads == 1
    assert providers == [("CPUExecutionProvider", {"arena_extend_strategy": "kSameAsRequested"})]

    engine = ONNXFaceEngine(tmp_path / "models", intra_op_threads=3, auto_download=False)
    assert engine.session_options.intra_op_num_threads == 3
    assert engine.session_options.inter_op_num_threads == 1
    assert all(p[0] == "CPUExecutionProvider" for p in engine.providers)

    # Verify 5-point Umeyama similarity transform recovers scaled + rotated + translated landmarks
    angle = np.deg2rad(15.0)
    rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]], dtype=np.float32)
    src_pts = (ARCFACE_REF_LMK_112 @ rot.T) * 2.0 + np.array([120.0, 85.0], dtype=np.float32)
    mat = estimate_similarity_transform(src_pts, ARCFACE_REF_LMK_112)
    src_h = np.hstack([src_pts, np.ones((5, 1), dtype=np.float32)])
    mapped = (mat @ src_h.T).T
    assert float(np.max(np.abs(mapped - ARCFACE_REF_LMK_112))) < 0.05

    dummy_img = np.zeros((480, 640, 3), dtype=np.uint8)
    aligned = align_face_112(dummy_img, src_pts)
    assert aligned.shape == (112, 112, 3)


# ---------------------------------------------------------------------------
# Test 4: Deterministic Chinese Whispers Clustering & Same-Photo Mutual Exclusion
# ---------------------------------------------------------------------------


def test_deterministic_chinese_whispers_and_same_photo_mutual_exclusion(tmp_path: Path) -> None:
    db, _cfg = _make_env(tmp_path)
    lib_root = tmp_path / "cluster_lib"
    lib_root.mkdir()

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="Clusters", root_path=str(lib_root)))

            def _add_asset(name: str) -> int:
                cur = wconn.execute(
                    """
                    INSERT INTO assets (
                        library_id, rel_path, dir_path, filename, stem, ext,
                        media_type, mime_type, file_size, mtime_ns,
                        captured_at_utc, captured_year, captured_month, captured_day
                    )
                    VALUES (?, ?, '', ?, ?, 'jpg', 'photo', 'image/jpeg', 1000, 1700000000000000000,
                            '2024-06-01T12:00:00Z', 2024, 6, 1)
                    RETURNING id
                    """,
                    (lib.id, name, name, name[:-4]),
                )
                return int(cur.fetchone()["id"])

            # Distinct base vectors for Person A, Person B, and Singleton Stranger
            base_a = _unit_vec(100)
            base_b = _unit_vec(200)
            base_stranger = _unit_vec(300)

            # 3 photos of Person A
            a_fids: list[int] = []
            for idx in range(3):
                aid = _add_asset(f"a_{idx}.jpg")
                fid = faces_q.upsert_face_detection(
                    wconn,
                    asset_id=aid,
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.25,
                    bbox_h=0.30,
                    landmarks_5pt=_frontal_landmarks(0.2, 0.2, 0.25, 0.30),
                    det_score=0.95,
                    quality_score=0.90 - idx * 0.05,
                    embedding_f32=_unit_vec(1000 + idx, noise_scale=0.04, base=base_a).tobytes(),
                    cluster_eligible=True,
                )
                a_fids.append(fid)

            # 3 photos of Person B
            b_fids: list[int] = []
            for idx in range(3):
                aid = _add_asset(f"b_{idx}.jpg")
                fid = faces_q.upsert_face_detection(
                    wconn,
                    asset_id=aid,
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.25,
                    bbox_h=0.30,
                    landmarks_5pt=_frontal_landmarks(0.2, 0.2, 0.25, 0.30),
                    det_score=0.95,
                    quality_score=0.88 - idx * 0.05,
                    embedding_f32=_unit_vec(2000 + idx, noise_scale=0.04, base=base_b).tobytes(),
                    cluster_eligible=True,
                )
                b_fids.append(fid)

            # 1 singleton stranger (must NOT form a cluster of size 1)
            stranger_aid = _add_asset("stranger.jpg")
            stranger_fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=stranger_aid,
                bbox_x=0.3,
                bbox_y=0.3,
                bbox_w=0.2,
                bbox_h=0.25,
                landmarks_5pt=_frontal_landmarks(0.3, 0.3, 0.2, 0.25),
                det_score=0.92,
                quality_score=0.85,
                embedding_f32=base_stranger.tobytes(),
                cluster_eligible=True,
            )

            # Same-photo mutual exclusion test: two faces with near-identical embeddings
            # appearing in the EXACT SAME photo must NEVER be merged into the same cluster!
            same_photo_aid = _add_asset("twins_same_photo.jpg")
            twin_base = _unit_vec(400)
            twin1_fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=same_photo_aid,
                bbox_x=0.1,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.3,
                landmarks_5pt=_frontal_landmarks(0.1, 0.2, 0.2, 0.3),
                det_score=0.94,
                quality_score=0.90,
                embedding_f32=_unit_vec(4001, noise_scale=0.01, base=twin_base).tobytes(),
                cluster_eligible=True,
            )
            twin2_fid = faces_q.upsert_face_detection(
                wconn,
                asset_id=same_photo_aid,
                bbox_x=0.6,
                bbox_y=0.2,
                bbox_w=0.2,
                bbox_h=0.3,
                landmarks_5pt=_frontal_landmarks(0.6, 0.2, 0.2, 0.3),
                det_score=0.94,
                quality_score=0.89,
                embedding_f32=_unit_vec(4002, noise_scale=0.01, base=twin_base).tobytes(),
                cluster_eligible=True,
            )

        res1 = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42)
        assert res1["clusters_created"] == 2
        assert res1["clustered_faces"] == 6

        def _cluster_signature() -> dict[int, int | None]:
            with db.read_conn() as rconn:
                return {
                    int(r["id"]): (int(r["cluster_id"]) if r["cluster_id"] is not None else None)
                    for r in rconn.execute("SELECT id, cluster_id FROM face_detections").fetchall()
                }

        sig1 = _cluster_signature()
        assert len({sig1[fid] for fid in a_fids}) == 1 and sig1[a_fids[0]] is not None
        assert len({sig1[fid] for fid in b_fids}) == 1 and sig1[b_fids[0]] is not None
        assert sig1[a_fids[0]] != sig1[b_fids[0]]
        assert sig1[stranger_fid] is None
        # Same-photo twins must NOT be clustered together!
        assert sig1[twin1_fid] is None or sig1[twin1_fid] != sig1[twin2_fid]

        # Deterministic repeatability: running again with seed=42 produces identical groupings
        res2 = run_face_clustering(db, sim_threshold=0.58, min_cluster_size=2, seed=42)
        assert res2 == res1
        sig2 = _cluster_signature()
        assert len({sig2[fid] for fid in a_fids}) == 1
        assert len({sig2[fid] for fid in b_fids}) == 1
        assert sig2[a_fids[0]] != sig2[b_fids[0]]
        assert sig2[stranger_fid] is None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Test 5: E2E face_detect -> Auto-Match -> Negative Constraint -> Re-cluster & Hot-Reload
# ---------------------------------------------------------------------------


def test_face_detect_auto_match_negative_constraint_fts_and_supervisor_hot_reload(
    tmp_path: Path,
) -> None:
    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "e2e_faces"
    _make_textured_photo(lib_root / "alice_1.jpg", seed=1)
    _make_textured_photo(lib_root / "alice_2.jpg", seed=2)
    _make_textured_photo(lib_root / "alice_3.jpg", seed=3)

    base_alice = _unit_vec(777)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="E2EFaces", root_path=str(lib_root)))

        reconcile_library(db, lib.id)
        with db.read_conn() as rconn:
            by_name = {
                str(r["filename"]): int(r["id"])
                for r in rconn.execute("SELECT id, filename FROM assets").fetchall()
            }

        # Drain ingest_fast + thumbs and verify thumb_gen auto-enqueued face_detect jobs!
        fake_emb_fn = lambda text: _unit_vec(abs(hash(text)) % 10000)[:384]  # noqa: E731
        run_worker_once(db, cfg, lanes=("ingest_fast", "thumbs"), embedder=fake_emb_fn)
        with db.read_conn() as rconn:
            fd_jobs = rconn.execute(
                "SELECT asset_id FROM jobs WHERE lane = 'face_cpu' AND job_type = 'face_detect'"
            ).fetchall()
            assert {int(r["asset_id"]) for r in fd_jobs} == set(by_name.values())

        # Process alice_1 & alice_2 with fake face engine -> triggers clustering
        engine1 = _FakeFaceEngine(
            [
                [
                    DetectedFace(
                        bbox_x=0.25,
                        bbox_y=0.20,
                        bbox_w=0.28,
                        bbox_h=0.35,
                        landmarks_5pt=_frontal_landmarks(0.25, 0.20, 0.28, 0.35),
                        det_score=0.96,
                        embedding_f32=_unit_vec(7771, noise_scale=0.03, base=base_alice),
                    ),
                    # Tiny ineligible face must still be stored with cluster_eligible=0
                    DetectedFace(
                        bbox_x=0.02,
                        bbox_y=0.02,
                        bbox_w=0.03,
                        bbox_h=0.03,
                        landmarks_5pt=_frontal_landmarks(0.02, 0.02, 0.03, 0.03),
                        det_score=0.90,
                        embedding_f32=_unit_vec(9999),
                    ),
                ],
                [
                    DetectedFace(
                        bbox_x=0.22,
                        bbox_y=0.18,
                        bbox_w=0.30,
                        bbox_h=0.36,
                        landmarks_5pt=_frontal_landmarks(0.22, 0.18, 0.30, 0.36),
                        det_score=0.95,
                        embedding_f32=_unit_vec(7772, noise_scale=0.03, base=base_alice),
                    )
                ],
            ]
        )
        r1 = process_face_detect(db, cfg, by_name["alice_1.jpg"], face_engine=engine1)
        r2 = process_face_detect(db, cfg, by_name["alice_2.jpg"], face_engine=engine1)
        assert r1["faces_detected"] == 2
        assert r1["unassigned_eligible"] == 1
        assert r2["faces_detected"] == 1

        # Cluster alice_1 + alice_2, then name cluster "Alice Vance"
        cl_res = run_face_clustering(db)
        assert cl_res["clusters_created"] == 1

        with db.write_tx() as wconn:
            overview = faces_q.list_people_overview(wconn)
            assert len(overview.clusters) == 1
            named = faces_q.name_cluster(
                wconn, overview.clusters[0].id, name="Alice Vance"
            )
            alice_id = named["person"].id

        # Detect alice_3 -> MUST auto-assign to "Alice Vance", update asset_search_docs.people_names,
        # and enqueue a deduplicated text_embed job!
        engine2 = _FakeFaceEngine(
            [
                [
                    DetectedFace(
                        bbox_x=0.24,
                        bbox_y=0.20,
                        bbox_w=0.28,
                        bbox_h=0.35,
                        landmarks_5pt=_frontal_landmarks(0.24, 0.20, 0.28, 0.35),
                        det_score=0.97,
                        embedding_f32=_unit_vec(7773, noise_scale=0.02, base=base_alice),
                    )
                ]
            ]
        )
        r3 = process_face_detect(db, cfg, by_name["alice_3.jpg"], face_engine=engine2)
        assert r3["auto_assigned"] == 1
        alice3_fid = r3["face_ids"][0]

        with db.read_conn() as rconn:
            doc = rconn.execute(
                "SELECT people_names FROM asset_search_docs WHERE asset_id = ?",
                (by_name["alice_3.jpg"],),
            ).fetchone()
            assert "Alice Vance" in str(doc["people_names"])
            te_job = rconn.execute(
                "SELECT id FROM jobs WHERE job_type = 'text_embed' AND asset_id = ? AND status = 'queued'",
                (by_name["alice_3.jpg"],),
            ).fetchone()
            assert te_job is not None
            # Search finds alice_3 by person name via FTS5
            found = assets_q.list_assets(rconn, q="Alice Vance")
            assert by_name["alice_3.jpg"] in {i.id for i in found.items}

        # Reject alice3_fid from Alice Vance -> permanent person_negative_constraints!
        with db.write_tx() as wconn:
            faces_q.reject_face(wconn, alice3_fid, person_id=alice_id)

        # Re-run clustering AND incremental matching -> rejected face MUST NEVER be re-assigned/suggested to Alice!
        run_face_clustering(db)
        with db.write_tx() as wconn:
            rematch = faces_q.match_face_to_people(wconn, alice3_fid)
            assert rematch["person_id"] != alice_id
            assert rematch["suggested_person_id"] != alice_id
            f_out = faces_q.get_face_detection(wconn, alice3_fid)
            assert f_out is not None
            assert f_out.person_id is None
            assert f_out.suggested_person_id is None

        # Verify WorkerSupervisor defaults include face_cpu and hot-reloads face_cpu_threads live
        assert "face_cpu" in SUPERVISOR_DEFAULT_LANES
        sup = WorkerSupervisor(
            db,
            cfg,
            lanes=("face_cpu",),
            poll_interval_s=0.1,
            settings_poll_s=0.1,
            enable_watchers=False,
            apply_nice=False,
            face_engine=engine2,
        )
        sup.start()
        try:
            assert sup.runtime_config.face_cpu_threads == 4
            with db.write_tx() as wconn:
                settings_q.patch_settings(wconn, {"face_cpu_threads": "6"})
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and sup.runtime_config.face_cpu_threads != 6:
                time.sleep(0.05)
            assert sup.runtime_config.face_cpu_threads == 6
        finally:
            sup.stop()
    finally:
        db.close()


def test_ensure_face_crop_skips_write_tx_on_disk_hit_and_uses_fast_proxy_or_vips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_face_crop avoids SQLite write contention on cache hits, cached proxies, and vips shrink-on-load."""
    import mirrormere.worker.handlers.faces as faces_handler

    db, cfg = _make_env(tmp_path)
    lib_root = tmp_path / "fast_crops"
    _make_textured_photo(lib_root / "p1.jpg", size=(1200, 900), seed=11)
    _make_textured_photo(lib_root / "p2.jpg", size=(1200, 900), seed=22)

    try:
        with db.write_tx() as wconn:
            lib = libs_q.create_library(wconn, LibraryCreate(name="FastCrops", root_path=str(lib_root)))

        reconcile_library(db, lib.id, enqueue_downstream=False)
        with db.read_conn() as rconn:
            aids = [int(r["id"]) for r in rconn.execute("SELECT id FROM assets ORDER BY id ASC").fetchall()]
        a1, a2 = aids

        with db.write_tx() as wconn:
            fid_proxy = faces_q.upsert_face_detection(
                wconn,
                asset_id=a1,
                bbox_x=0.25,
                bbox_y=0.2,
                bbox_w=0.25,
                bbox_h=0.3,
                landmarks_5pt=_frontal_landmarks(0.25, 0.2, 0.25, 0.3),
                det_score=0.95,
                quality_score=0.9,
                embedding_f32=_unit_vec(1).tobytes(),
            )
            wconn.execute(
                "UPDATE face_detections SET face_crop_rel_path = ? WHERE id = ?",
                (f"faces/{fid_proxy % 256:02x}/{fid_proxy}.webp", fid_proxy),
            )
            fid_orig = faces_q.upsert_face_detection(
                wconn,
                asset_id=a2,
                bbox_x=0.3,
                bbox_y=0.25,
                bbox_w=0.25,
                bbox_h=0.3,
                landmarks_5pt=_frontal_landmarks(0.3, 0.25, 0.25, 0.3),
                det_score=0.95,
                quality_score=0.9,
                embedding_f32=_unit_vec(2).tobytes(),
            )
            wconn.execute(
                "UPDATE face_detections SET face_crop_rel_path = ? WHERE id = ?",
                (f"faces/{fid_orig % 256:02x}/{fid_orig}.webp", fid_orig),
            )

        # Put a cached grid_640 proxy on disk for a1 (no DB write needed)
        grid_rel = f"grid_640/{a1 % 256:02x}/{a1}.webp"
        grid_abs = cfg.proxies_dir / grid_rel
        grid_abs.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 480), color=(40, 120, 180)).save(grid_abs, format="WEBP", quality=80)

        def _forbid_write_tx():
            raise AssertionError("ensure_face_crop must NOT acquire db.write_tx() here")

        def _forbid_ensure_proxy(*_args: object, **_kwargs: object) -> Path:
            raise AssertionError("ensure_face_crop must NOT call ensure_proxy()")

        monkeypatch.setattr(db, "write_tx", _forbid_write_tx)
        monkeypatch.setattr(faces_handler, "ensure_proxy", _forbid_ensure_proxy)

        # 1. Missing crop for a1 generates from cached grid_640 proxy with zero write_tx()
        p_proxy = ensure_face_crop(db, cfg, fid_proxy)
        assert p_proxy.is_file()
        with Image.open(p_proxy) as im:
            assert im.size == (FACE_CROP_SIZE, FACE_CROP_SIZE)
            assert im.format == "WEBP"

        # 2. Second call hits deterministic disk fast path with zero write_tx()
        assert ensure_face_crop(db, cfg, fid_proxy) == p_proxy

        # 3. Missing crop for a2 (no cached proxy) uses pyvips shrink-on-load with zero write_tx() & no ensure_proxy()
        p_orig = ensure_face_crop(db, cfg, fid_orig)
        assert p_orig.is_file()
        with Image.open(p_orig) as im:
            assert im.size == (FACE_CROP_SIZE, FACE_CROP_SIZE)
            assert im.format == "WEBP"
    finally:
        db.close()
