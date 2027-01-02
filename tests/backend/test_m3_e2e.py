"""Milestone 3 End-to-End Integration Verification for Mirrormere.

Covers every Milestone 3 acceptance gate end-to-end across DB, Worker, REST API, Media, and CLI:
1. Zero VRAM contention gate: real CPU-only ONNX Runtime InferenceSession matching
   `ONNXFaceEngine` (`build_cpu_session_options`) verifying `CPUExecutionProvider`,
   0 MiB GPU VRAM on `nvidia-smi` for our Python PID, and bounded worker RSS.
2. Aging & multi-prototype matching: person with two distinct era prototypes matches
   faces from both eras accurately while a lookalike below the 0.06 margin is NOT auto-assigned.
3. Negative constraint permanence & bit-for-bit undo: `POST /api/faces/{id}/reject`
   followed by incremental matching AND `POST /api/people/recluster?sync=true` never
   re-assigns or suggests that face to the rejected person; multi-face `POST /api/people/merge`
   followed by `POST /api/people/undo` restores `face_detections`, `people`, `person_prototypes`,
   `vec_person_centroids`, and `asset_search_docs.people_names` bit-for-bit.
4. Search, Media & CLI integration: `POST /api/people/clusters/{id}/name` immediately updates
   `asset_search_docs.people_names` so `GET /api/search?q=<name>` and
   `GET /api/search?person_ids=1,2` find the photos; `GET /media/face/{id}` serves an
   immutable 160x160 WebP crop without touching read-only source files; `mirrormere people --json`
   returns clean JSON.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import resource
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.faces import (
    match_face_to_people,
    rebuild_person_prototypes,
    upsert_face_detection,
)
from mirrormere.worker.handlers.faces import (
    DetectedFace,
    build_cpu_session_options,
    process_face_detect,
)


def _make_config(tmp_path: Path) -> BootstrapConfig:
    cfg = BootstrapConfig(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        config_dir=tmp_path / "config",
    )
    cfg.ensure_directories()
    return cfg


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(512).astype(np.float32)
    vec /= np.float32(np.linalg.norm(vec))
    return vec


def _mix_unit(a: np.ndarray, b: np.ndarray, alpha: float) -> np.ndarray:
    """Blend unit vectors (1 - alpha) * a + alpha * b and re-normalize to unit length."""
    vec = ((1.0 - alpha) * a + alpha * b).astype(np.float32)
    vec /= np.float32(np.linalg.norm(vec))
    return vec


def _frontal_landmarks(cx: float, cy: float, w: float, h: float) -> list[list[float]]:
    return [
        [cx - 0.18 * w, cy - 0.12 * h],  # left eye
        [cx + 0.18 * w, cy - 0.12 * h],  # right eye
        [cx, cy + 0.04 * h],  # nose
        [cx - 0.15 * w, cy + 0.22 * h],  # left mouth
        [cx + 0.15 * w, cy + 0.22 * h],  # right mouth
    ]


def _create_sharp_portrait_jpeg(path: Path, bg_rgb: tuple[int, int, int]) -> bytes:
    """Create a crisp 640x480 textured JPEG so Laplacian sharpness passes quality gating."""
    img = Image.new("RGB", (640, 480), bg_rgb)
    draw = ImageDraw.Draw(img)
    for x in range(16, 624, 24):
        draw.line([(x, 16), (x, 464)], fill=(235, 235, 235), width=2)
    for y in range(16, 464, 24):
        draw.line([(16, y), (624, y)], fill=(30, 30, 30), width=2)
    draw.ellipse([100, 80, 260, 260], fill=(220, 180, 150), outline=(25, 25, 25), width=4)
    draw.ellipse([360, 80, 520, 260], fill=(205, 165, 135), outline=(25, 25, 25), width=4)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="JPEG", quality=92)
    return path.read_bytes()


def _insert_photo_asset(
    conn: Any,
    *,
    library_id: int,
    rel_path: str,
    captured_at_utc: str,
    file_size: int = 123456,
) -> int:
    dt = datetime.fromisoformat(captured_at_utc.replace("Z", "+00:00"))
    p = Path(rel_path)
    dir_path = "" if str(p.parent) == "." else str(p.parent)
    cur = conn.execute(
        """
        INSERT INTO assets (
            library_id, rel_path, dir_path, filename, stem, ext, media_type, mime_type,
            file_size, mtime_ns, width, height, aspect_ratio,
            captured_at_utc, captured_year, captured_month, captured_day
        )
        VALUES (?, ?, ?, ?, ?, ?, 'photo', 'image/jpeg', ?, 1000, 640, 480, 1.3333, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            library_id,
            rel_path,
            dir_path,
            p.name,
            p.stem,
            p.suffix.lower() or ".jpg",
            file_size,
            captured_at_utc,
            dt.year,
            dt.month,
            dt.day,
        ),
    )
    aid = int(cur.fetchone()["id"])
    sync_asset_search_doc(conn, aid)
    return aid


class _ScriptedFaceEngine:
    """Deterministic FaceEngine returning scripted detections in sequence per call."""

    model_id = "insightface/buffalo_l"

    def __init__(self, script: list[list[DetectedFace]]) -> None:
        self._script = list(script)
        self._index = 0

    def detect_and_embed(self, rgb_image: np.ndarray) -> list[DetectedFace]:
        if self._index >= len(self._script):
            return []
        out = self._script[self._index]
        self._index += 1
        return out


# ----------------------------------------------------------------------------
# Gate 1: Zero VRAM contention (real CPU ONNX Runtime session + nvidia-smi)
# ----------------------------------------------------------------------------


def _pb_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_ld(field_num: int, data: bytes) -> bytes:
    return _pb_varint((field_num << 3) | 2) + _pb_varint(len(data)) + data


def _pb_vi(field_num: int, val: int) -> bytes:
    return _pb_varint((field_num << 3) | 0) + _pb_varint(val)


def _build_minimal_onnx_identity_512() -> bytes:
    """Build a valid minimal ONNX IR v7 / opset 13 Identity graph on float32[1, 512]."""
    shape = _pb_ld(1, _pb_vi(1, 1)) + _pb_ld(1, _pb_vi(1, 512))
    tensor_type = _pb_vi(1, 1) + _pb_ld(2, shape)  # elem_type=1 (FLOAT)
    type_proto = _pb_ld(1, tensor_type)
    inp = _pb_ld(1, b"x") + _pb_ld(2, type_proto)
    out = _pb_ld(1, b"y") + _pb_ld(2, type_proto)
    node = _pb_ld(1, b"x") + _pb_ld(2, b"y") + _pb_ld(4, b"Identity")
    graph = _pb_ld(1, node) + _pb_ld(2, b"face_cpu_smoke") + _pb_ld(11, inp) + _pb_ld(12, out)
    opset = _pb_ld(1, b"") + _pb_vi(2, 13)
    return _pb_vi(1, 7) + _pb_ld(7, graph) + _pb_ld(8, opset)


def test_m3_zero_vram_cpu_onnx_session_and_rss_budget() -> None:
    """Prove CPU-only ONNX Runtime session uses 0 MiB GPU VRAM and stays within RSS budget."""
    available = ort.get_available_providers()
    assert "CPUExecutionProvider" in available
    assert not any(
        gpu_ep in available
        for gpu_ep in ("CUDAExecutionProvider", "TensorrtExecutionProvider", "ROCMExecutionProvider")
    ), f"Unexpected GPU ONNX provider installed: {available}"

    rss_before_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0

    opts, providers = build_cpu_session_options(intra_op_threads=4)
    assert providers[0][0] == "CPUExecutionProvider"

    sess = ort.InferenceSession(
        _build_minimal_onnx_identity_512(),
        sess_options=opts,
        providers=providers,
    )
    assert sess.get_providers() == ["CPUExecutionProvider"]

    vec = _unit_vec(123).reshape(1, 512)
    (out,) = sess.run(["y"], {"x": vec})
    assert out.shape == (1, 512)
    assert np.allclose(out, vec)

    # Zero VRAM contention check against nvidia-smi when NVIDIA GPU is present on host
    if shutil.which("nvidia-smi"):
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if smi.returncode == 0:
            my_pid = str(os.getpid())
            leaked = [
                line.strip()
                for line in smi.stdout.splitlines()
                if line.strip() and line.strip().split(",")[0].strip() == my_pid
            ]
            assert leaked == [], f"CPU ONNX face session allocated GPU VRAM: {leaked}"

    # Verify the ONNX session itself does not spike RSS and cumulative test process stays bounded
    rss_after_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    rss_delta_mib = rss_after_mib - rss_before_mib
    assert rss_delta_mib < 512.0, f"CPU ONNX session RSS delta too high: {rss_delta_mib:.1f} MiB"
    assert rss_after_mib < 1536.0, f"Peak RSS unexpectedly high: {rss_after_mib:.1f} MiB"


# ----------------------------------------------------------------------------
# Gate 2: Aging & multi-prototype matching + 0.06 margin gate
# ----------------------------------------------------------------------------


def test_m3_aging_multi_prototype_matching_and_margin_gate(tmp_path: Path) -> None:
    """Two era prototypes match both eras accurately; ambiguous lookalike (<0.06 margin) is not auto-assigned."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    photos_dir = tmp_path / "photos"
    era_2015 = _unit_vec(101)
    # Orthogonal-ish second era representing ~10 years of aging (cosine sim ~0.35 with era_2015)
    era_2025_orth = _unit_vec(202)
    era_2025 = _mix_unit(era_2015, era_2025_orth, 0.72)
    person_b_vec = _unit_vec(303)

    img_paths = [
        photos_dir / "a_2015_seed.jpg",
        photos_dir / "a_2025_seed.jpg",
        photos_dir / "b_seed.jpg",
        photos_dir / "a_2015_new.jpg",
        photos_dir / "a_2025_new.jpg",
        photos_dir / "lookalike.jpg",
    ]
    for idx, p in enumerate(img_paths):
        _create_sharp_portrait_jpeg(p, (50 + idx * 20, 90, 140))

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("AgingLib", str(photos_dir)),
            ).fetchone()["id"]
        )
        a_2015_seed = _insert_photo_asset(conn, library_id=lib_id, rel_path="a_2015_seed.jpg", captured_at_utc="2015-06-01T10:00:00Z")
        a_2025_seed = _insert_photo_asset(conn, library_id=lib_id, rel_path="a_2025_seed.jpg", captured_at_utc="2025-06-01T10:00:00Z")
        b_seed = _insert_photo_asset(conn, library_id=lib_id, rel_path="b_seed.jpg", captured_at_utc="2024-06-01T10:00:00Z")
        a_2015_new = _insert_photo_asset(conn, library_id=lib_id, rel_path="a_2015_new.jpg", captured_at_utc="2015-07-01T10:00:00Z")
        a_2025_new = _insert_photo_asset(conn, library_id=lib_id, rel_path="a_2025_new.jpg", captured_at_utc="2025-07-01T10:00:00Z")
        lookalike_asset = _insert_photo_asset(conn, library_id=lib_id, rel_path="lookalike.jpg", captured_at_utc="2024-08-01T10:00:00Z")

        person_a = int(
            conn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('PersonA', 'persona') RETURNING id"
            ).fetchone()["id"]
        )
        person_b = int(
            conn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('PersonB', 'personb') RETURNING id"
            ).fetchone()["id"]
        )

        f_a15 = upsert_face_detection(
            conn,
            asset_id=a_2015_seed,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.25,
            bbox_h=0.35,
            landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
            det_score=0.96,
            quality_score=0.90,
            embedding_f32=era_2015.tobytes(),
        )
        f_a25 = upsert_face_detection(
            conn,
            asset_id=a_2025_seed,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.25,
            bbox_h=0.35,
            landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
            det_score=0.97,
            quality_score=0.92,
            embedding_f32=era_2025.tobytes(),
        )
        f_b = upsert_face_detection(
            conn,
            asset_id=b_seed,
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.25,
            bbox_h=0.35,
            landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
            det_score=0.95,
            quality_score=0.89,
            embedding_f32=person_b_vec.tobytes(),
        )

        # Confirm both era faces for PersonA and pin them as era exemplars
        conn.execute(
            "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed', is_exemplar = 1 WHERE id IN (?, ?)",
            (person_a, f_a15, f_a25),
        )
        conn.execute(
            "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed', is_exemplar = 1 WHERE id = ?",
            (person_b, f_b),
        )
        proto_count_a = rebuild_person_prototypes(conn, person_a)
        rebuild_person_prototypes(conn, person_b)
        assert proto_count_a >= 3  # primary_centroid + 2 distinct era exemplars

    # Detect new faces through the full worker handler `process_face_detect`
    new_2015_vec = _mix_unit(era_2015, _unit_vec(404), 0.10)  # close to 2015 era
    new_2025_vec = _mix_unit(era_2025, _unit_vec(505), 0.10)  # close to 2025 era
    # Lookalike almost halfway between PersonA (era_2025) and PersonB -> sim ~0.71 to both, margin ~0.015 < 0.06
    lookalike_vec = _mix_unit(era_2025, person_b_vec, 0.49)

    engine = _ScriptedFaceEngine(
        [
            [
                DetectedFace(
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.25,
                    bbox_h=0.35,
                    landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
                    det_score=0.94,
                    embedding_f32=new_2015_vec,
                    face_pixel_size=120,
                    sharpness_score=180.0,
                )
            ],
            [
                DetectedFace(
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.25,
                    bbox_h=0.35,
                    landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
                    det_score=0.95,
                    embedding_f32=new_2025_vec,
                    face_pixel_size=120,
                    sharpness_score=180.0,
                )
            ],
            [
                DetectedFace(
                    bbox_x=0.2,
                    bbox_y=0.2,
                    bbox_w=0.25,
                    bbox_h=0.35,
                    landmarks_5pt=_frontal_landmarks(0.325, 0.375, 0.25, 0.35),
                    det_score=0.93,
                    embedding_f32=lookalike_vec,
                    face_pixel_size=120,
                    sharpness_score=180.0,
                )
            ],
        ]
    )

    res_15 = process_face_detect(db, cfg, a_2015_new, face_engine=engine, enqueue_downstream=False)
    res_25 = process_face_detect(db, cfg, a_2025_new, face_engine=engine, enqueue_downstream=False)
    res_look = process_face_detect(db, cfg, lookalike_asset, face_engine=engine, enqueue_downstream=False)

    assert res_15["auto_assigned"] == 1
    assert res_25["auto_assigned"] == 1
    assert res_look["auto_assigned"] == 0

    with db.read_conn() as conn:
        row_15 = conn.execute(
            "SELECT person_id, assignment_state FROM face_detections WHERE asset_id = ?",
            (a_2015_new,),
        ).fetchone()
        row_25 = conn.execute(
            "SELECT person_id, assignment_state FROM face_detections WHERE asset_id = ?",
            (a_2025_new,),
        ).fetchone()
        row_look = conn.execute(
            "SELECT person_id, assignment_state, suggested_person_id FROM face_detections WHERE asset_id = ?",
            (lookalike_asset,),
        ).fetchone()

    assert row_15["person_id"] == person_a and row_15["assignment_state"] == "auto_assigned"
    assert row_25["person_id"] == person_a and row_25["assignment_state"] == "auto_assigned"
    # Ambiguous lookalike below 0.06 margin MUST NOT be auto-assigned
    assert row_look["person_id"] is None
    assert row_look["assignment_state"] == "auto_suggested"

    db.close()


# ----------------------------------------------------------------------------
# Gate 3: Negative constraint permanence & bit-for-bit merge undo
# ----------------------------------------------------------------------------


def test_m3_negative_constraint_and_bit_for_bit_merge_undo(tmp_path: Path) -> None:
    """Rejecting a face permanently blocks re-assignment; merge + undo restores DB bit-for-bit."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    vec_a = _unit_vec(11)
    vec_b = _unit_vec(22)
    vec_a_reject = _mix_unit(vec_a, _unit_vec(33), 0.05)  # cosine sim > 0.99 to Person A!

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("UndoLib", str(tmp_path / "photos")),
            ).fetchone()["id"]
        )
        assets = [
            _insert_photo_asset(
                conn,
                library_id=lib_id,
                rel_path=f"p_{i}.jpg",
                captured_at_utc=f"2024-05-0{i + 1}T12:00:00Z",
            )
            for i in range(5)
        ]
        person_a = int(
            conn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('Alice', 'alice') RETURNING id"
            ).fetchone()["id"]
        )
        person_b = int(
            conn.execute(
                "INSERT INTO people (display_name, sort_name) VALUES ('Bob', 'bob') RETURNING id"
            ).fetchone()["id"]
        )

        f_a1 = upsert_face_detection(
            conn,
            asset_id=assets[0],
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_w=0.2,
            bbox_h=0.2,
            landmarks_5pt=_frontal_landmarks(0.2, 0.2, 0.2, 0.2),
            det_score=0.97,
            quality_score=0.91,
            embedding_f32=vec_a.tobytes(),
        )
        f_a_rejected = upsert_face_detection(
            conn,
            asset_id=assets[1],
            bbox_x=0.1,
            bbox_y=0.1,
            bbox_w=0.2,
            bbox_h=0.2,
            landmarks_5pt=_frontal_landmarks(0.2, 0.2, 0.2, 0.2),
            det_score=0.95,
            quality_score=0.88,
            embedding_f32=vec_a_reject.tobytes(),
        )
        f_b1 = upsert_face_detection(
            conn,
            asset_id=assets[2],
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.2,
            bbox_h=0.2,
            landmarks_5pt=_frontal_landmarks(0.3, 0.3, 0.2, 0.2),
            det_score=0.96,
            quality_score=0.90,
            embedding_f32=vec_b.tobytes(),
        )
        f_b2 = upsert_face_detection(
            conn,
            asset_id=assets[3],
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.2,
            bbox_h=0.2,
            landmarks_5pt=_frontal_landmarks(0.3, 0.3, 0.2, 0.2),
            det_score=0.94,
            quality_score=0.87,
            embedding_f32=_mix_unit(vec_b, _unit_vec(44), 0.08).tobytes(),
        )
        f_b3 = upsert_face_detection(
            conn,
            asset_id=assets[4],
            bbox_x=0.2,
            bbox_y=0.2,
            bbox_w=0.2,
            bbox_h=0.2,
            landmarks_5pt=_frontal_landmarks(0.3, 0.3, 0.2, 0.2),
            det_score=0.93,
            quality_score=0.86,
            embedding_f32=_mix_unit(vec_b, _unit_vec(55), 0.12).tobytes(),
        )

        conn.execute(
            "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed' WHERE id = ?",
            (person_a, f_a1),
        )
        conn.execute(
            "UPDATE face_detections SET person_id = ?, assignment_state = 'auto_assigned' WHERE id = ?",
            (person_a, f_a_rejected),
        )
        conn.execute(
            "UPDATE face_detections SET person_id = ?, assignment_state = 'user_confirmed' WHERE id IN (?, ?, ?)",
            (person_b, f_b1, f_b2, f_b3),
        )
        rebuild_person_prototypes(conn, person_a)
        rebuild_person_prototypes(conn, person_b)
        for aid in assets:
            sync_asset_search_doc(conn, aid)

    app = create_app(
        config=cfg,
        db=db,
        csrf_token="m3-csrf-undo",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        probe_llama_in_status=False,
    )

    def _capture_full_state() -> dict[str, Any]:
        with db.read_conn() as conn:
            faces_state = [
                (
                    int(r["id"]),
                    r["person_id"],
                    r["assignment_state"],
                    r["suggested_person_id"],
                    r["cluster_id"],
                    int(r["is_exemplar"]),
                )
                for r in conn.execute(
                    """
                    SELECT id, person_id, assignment_state, suggested_person_id, cluster_id, is_exemplar
                    FROM face_detections ORDER BY id ASC
                    """
                ).fetchall()
            ]
            people_state = [
                (
                    int(r["id"]),
                    str(r["display_name"]),
                    r["cover_face_id"],
                    int(r["confirmed_face_count"]),
                    int(r["auto_face_count"]),
                    int(r["is_hidden"]),
                    int(r["is_favorite"]),
                    r["merged_into_person_id"],
                )
                for r in conn.execute(
                    """
                    SELECT id, display_name, cover_face_id, confirmed_face_count,
                           auto_face_count, is_hidden, is_favorite, merged_into_person_id
                    FROM people ORDER BY id ASC
                    """
                ).fetchall()
            ]
            protos_state = [
                (
                    int(r["person_id"]),
                    str(r["prototype_type"]),
                    r["source_face_id"],
                    int(r["sample_count"]),
                    bytes(r["embedding_f32"]),
                )
                for r in conn.execute(
                    """
                    SELECT person_id, prototype_type, source_face_id, sample_count, embedding_f32
                    FROM person_prototypes
                    ORDER BY person_id ASC, prototype_type ASC, COALESCE(source_face_id, -1) ASC
                    """
                ).fetchall()
            ]
            vec_centroids_state = [
                (int(r["person_id"]), str(r["prototype_type"]), bytes(r["embedding"]))
                for r in conn.execute(
                    """
                    SELECT person_id, prototype_type, embedding
                    FROM vec_person_centroids
                    ORDER BY person_id ASC, prototype_type ASC, prototype_id ASC
                    """
                ).fetchall()
            ]
            search_names = [
                (int(r["asset_id"]), str(r["people_names"]))
                for r in conn.execute(
                    "SELECT asset_id, people_names FROM asset_search_docs ORDER BY asset_id ASC"
                ).fetchall()
            ]
        return {
            "faces": faces_state,
            "people": people_state,
            "protos": protos_state,
            "vec_centroids": vec_centroids_state,
            "search_names": search_names,
        }

    with TestClient(app) as client:
        headers = {CSRF_HEADER: "m3-csrf-undo"}

        # 1. Reject f_a_rejected from Alice via HTTP
        rej = client.post(
            f"/api/faces/{f_a_rejected}/reject",
            json={"person_id": person_a},
            headers=headers,
        )
        assert rej.status_code == 200
        assert rej.json()["face"]["person_id"] is None

        # 2. Re-run BOTH incremental match_face_to_people AND POST /api/people/recluster?sync=true
        with db.write_tx() as conn:
            match_res = match_face_to_people(conn, f_a_rejected)
        assert match_res["person_id"] != person_a
        assert match_res["suggested_person_id"] != person_a

        recluster_res = client.post("/api/people/recluster?sync=true", headers=headers)
        assert recluster_res.status_code == 200
        assert recluster_res.json()["status"] == "completed"

        with db.read_conn() as conn:
            neg = conn.execute(
                "SELECT 1 FROM person_negative_constraints WHERE face_id = ? AND rejected_person_id = ?",
                (f_a_rejected, person_a),
            ).fetchone()
            row_after = conn.execute(
                "SELECT person_id, suggested_person_id, assignment_state FROM face_detections WHERE id = ?",
                (f_a_rejected,),
            ).fetchone()
        assert neg is not None
        assert row_after["person_id"] != person_a
        assert row_after["suggested_person_id"] != person_a

        # 3. Snapshot bit-for-bit DB state BEFORE multi-face merge
        before_merge = _capture_full_state()

        # 4. Merge Bob (3 faces) into Alice via HTTP
        merge_res = client.post(
            "/api/people/merge",
            json={"source_person_ids": [person_b], "target_person_id": person_a},
            headers=headers,
        )
        assert merge_res.status_code == 200
        merge_data = merge_res.json()
        merge_batch_uuid = merge_data["batch_uuid"]
        assert merge_data["target_person"]["id"] == person_a
        assert merge_data["target_person"]["face_count"] == 4  # 1 Alice + 3 Bob

        during_merge = _capture_full_state()
        assert during_merge != before_merge

        # 5. Undo merge via POST /api/people/undo and assert exact bit-for-bit restoration!
        undo_res = client.post(
            "/api/people/undo",
            json={"batch_uuid": merge_batch_uuid},
            headers=headers,
        )
        assert undo_res.status_code == 200
        undo_payload = undo_res.json()
        assert undo_payload["undone_batch_uuid"] == merge_batch_uuid
        assert undo_payload["affected_faces"] >= 3
        assert undo_payload["affected_people"] >= 2

        after_undo = _capture_full_state()
        assert after_undo == before_merge

    db.close()


# ----------------------------------------------------------------------------
# Gate 4: Cluster naming -> Search, Media 160x160 immutable WebP, Read-Only & CLI
# ----------------------------------------------------------------------------


def test_m3_cluster_name_search_media_crop_readonly_and_cli(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Naming clusters updates FTS5 & multi-person search; /media/face/{id} is immutable 160x160 WebP; CLI JSON clean."""
    cfg = _make_config(tmp_path)
    db = Database(cfg.catalog_db_path)
    db.migrate(backups_dir=cfg.backups_dir)

    photos_dir = tmp_path / "readonly_photos"
    evie_p1 = photos_dir / "evie_solo.jpg"
    matt_p1 = photos_dir / "matt_solo.jpg"
    shared_p = photos_dir / "evie_and_matt.jpg"

    b1 = _create_sharp_portrait_jpeg(evie_p1, (60, 90, 130))
    b2 = _create_sharp_portrait_jpeg(matt_p1, (130, 80, 60))
    b3 = _create_sharp_portrait_jpeg(shared_p, (80, 120, 90))
    orig_hashes = {
        evie_p1: hashlib.sha256(b1).hexdigest(),
        matt_p1: hashlib.sha256(b2).hexdigest(),
        shared_p: hashlib.sha256(b3).hexdigest(),
    }
    orig_mtimes = {p: p.stat().st_mtime_ns for p in orig_hashes}

    # Enforce strict read-only permissions on source photo folder & files
    for p in orig_hashes:
        os.chmod(p, 0o444)
    os.chmod(photos_dir, 0o555)

    try:
        with db.write_tx() as conn:
            lib_id = int(
                conn.execute(
                    "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                    ("ReadOnlyPeople", str(photos_dir)),
                ).fetchone()["id"]
            )
            a_evie = _insert_photo_asset(conn, library_id=lib_id, rel_path="evie_solo.jpg", captured_at_utc="2024-09-01T15:00:00Z", file_size=len(b1))
            a_matt = _insert_photo_asset(conn, library_id=lib_id, rel_path="matt_solo.jpg", captured_at_utc="2024-09-02T15:00:00Z", file_size=len(b2))
            a_both = _insert_photo_asset(conn, library_id=lib_id, rel_path="evie_and_matt.jpg", captured_at_utc="2024-09-03T15:00:00Z", file_size=len(b3))

        evie_base = _unit_vec(701)
        matt_base = _unit_vec(802)

        engine = _ScriptedFaceEngine(
            [
                # evie_solo.jpg
                [
                    DetectedFace(
                        bbox_x=0.16,
                        bbox_y=0.17,
                        bbox_w=0.25,
                        bbox_h=0.37,
                        landmarks_5pt=_frontal_landmarks(0.285, 0.355, 0.25, 0.37),
                        det_score=0.97,
                        embedding_f32=evie_base,
                        face_pixel_size=140,
                        sharpness_score=200.0,
                    )
                ],
                # matt_solo.jpg
                [
                    DetectedFace(
                        bbox_x=0.56,
                        bbox_y=0.17,
                        bbox_w=0.25,
                        bbox_h=0.37,
                        landmarks_5pt=_frontal_landmarks(0.685, 0.355, 0.25, 0.37),
                        det_score=0.96,
                        embedding_f32=matt_base,
                        face_pixel_size=140,
                        sharpness_score=200.0,
                    )
                ],
                # evie_and_matt.jpg (both people in one frame!)
                [
                    DetectedFace(
                        bbox_x=0.16,
                        bbox_y=0.17,
                        bbox_w=0.25,
                        bbox_h=0.37,
                        landmarks_5pt=_frontal_landmarks(0.285, 0.355, 0.25, 0.37),
                        det_score=0.95,
                        embedding_f32=_mix_unit(evie_base, _unit_vec(702), 0.08),
                        face_pixel_size=140,
                        sharpness_score=200.0,
                    ),
                    DetectedFace(
                        bbox_x=0.56,
                        bbox_y=0.17,
                        bbox_w=0.25,
                        bbox_h=0.37,
                        landmarks_5pt=_frontal_landmarks(0.685, 0.355, 0.25, 0.37),
                        det_score=0.95,
                        embedding_f32=_mix_unit(matt_base, _unit_vec(803), 0.08),
                        face_pixel_size=140,
                        sharpness_score=200.0,
                    ),
                ],
            ]
        )

        # Run face_detect on all 3 photos without touching originals
        for aid in (a_evie, a_matt, a_both):
            res = process_face_detect(db, cfg, aid, face_engine=engine, enqueue_downstream=False)
            assert res["faces_detected"] >= 1

        app = create_app(
            config=cfg,
            db=db,
            csrf_token="m3-csrf-search",
            enable_theme_watcher=False,
            allow_hyprctl=False,
            probe_llama_in_status=False,
        )

        with TestClient(app) as client:
            headers = {CSRF_HEADER: "m3-csrf-search"}

            # Run deterministic Chinese Whispers clustering via API
            clust_res = client.post("/api/people/recluster?sync=true", headers=headers)
            assert clust_res.status_code == 200
            assert clust_res.json()["status"] == "completed"

            overview = client.get("/api/people").json()
            assert len(overview["clusters"]) == 2
            assert overview["stats"]["unnamed_clusters"] == 2

            # Identify which cluster belongs to evie_solo vs matt_solo
            evie_cluster = next(
                c
                for c in overview["clusters"]
                if any(f["asset_id"] == a_evie for f in c["sample_faces"])
            )
            matt_cluster = next(
                c
                for c in overview["clusters"]
                if any(f["asset_id"] == a_matt for f in c["sample_faces"])
            )

            # Name both clusters via POST /api/people/clusters/{id}/name
            r_evie = client.post(
                f"/api/people/clusters/{evie_cluster['id']}/name",
                json={"name": "Evie"},
                headers=headers,
            )
            assert r_evie.status_code == 200
            evie_id = r_evie.json()["person"]["id"]

            r_matt = client.post(
                f"/api/people/clusters/{matt_cluster['id']}/name",
                json={"name": "Matt"},
                headers=headers,
            )
            assert r_matt.status_code == 200
            matt_id = r_matt.json()["person"]["id"]

            # Confirm asset_search_docs.people_names immediately updated
            with db.read_conn() as conn:
                both_names = str(
                    conn.execute(
                        "SELECT people_names FROM asset_search_docs WHERE asset_id = ?",
                        (a_both,),
                    ).fetchone()["people_names"]
                )
            assert "Evie" in both_names and "Matt" in both_names

            # GET /api/search?q=Evie finds both Evie photos
            q_evie = client.get("/api/search", params={"q": "Evie", "mode": "keyword"})
            assert q_evie.status_code == 200
            q_evie_ids = {item["id"] for item in q_evie.json()["items"]}
            assert q_evie_ids == {a_evie, a_both}

            # GET /api/search?person_ids=evie,matt AND filter finds ONLY shared photo
            both_search = client.get(
                "/api/search",
                params={"person_ids": f"{evie_id},{matt_id}", "mode": "keyword"},
            )
            assert both_search.status_code == 200
            assert {item["id"] for item in both_search.json()["items"]} == {a_both}

            # GET /api/assets?person_ids=evie,matt matches too
            both_assets = client.get(
                "/api/assets",
                params={"person_ids": f"{evie_id},{matt_id}"},
            )
            assert both_assets.status_code == 200
            assert {item["id"] for item in both_assets.json()["items"]} == {a_both}

            # AssetDetail includes faces with user_confirmed state & /media/face/{id} crop_url
            detail = client.get(f"/api/assets/{a_both}").json()
            assert len(detail["faces"]) == 2
            assert all(f["assignment_state"] == "user_confirmed" for f in detail["faces"])
            face_crop_url = detail["faces"][0]["crop_url"]
            assert face_crop_url == f"/media/face/{detail['faces'][0]['id']}"

            # Delete cached crop file to also prove on-demand generation from read-only originals!
            for webp in (cfg.cache_dir / "faces").rglob("*.webp"):
                webp.unlink()

            # GET /media/face/{id} serves private 160x160 WebP
            crop_resp = client.get(face_crop_url)
            assert crop_resp.status_code == 200
            assert crop_resp.headers["content-type"] == "image/webp"
            assert "private" in crop_resp.headers.get("cache-control", "")
            assert "public" not in crop_resp.headers.get("cache-control", "")
            with Image.open(io.BytesIO(crop_resp.content)) as crop_img:
                assert crop_img.size == (160, 160)
                assert crop_img.format == "WEBP"

            # Verify Settings Faces keys round-trip cleanly via GET/PATCH /api/settings
            settings_patch = client.patch(
                "/api/settings",
                json={
                    "updates": {
                        "face_cpu_threads": "2",
                        "face_auto_assign_threshold": "0.65",
                        "face_suggest_threshold": "0.55",
                        "face_min_margin": "0.08",
                        "face_det_min_score": "0.62",
                    }
                },
                headers=headers,
            )
            assert settings_patch.status_code == 200
            s_out = settings_patch.json()["settings"]
            assert s_out["face_cpu_threads"] == "2"
            assert s_out["face_auto_assign_threshold"] == "0.65"
            assert s_out["face_suggest_threshold"] == "0.55"
            assert s_out["face_min_margin"] == "0.08"
            assert s_out["face_det_min_score"] == "0.62"

        # CLI check: mirrormere people --json & mirrormere search --person-id ... --json
        monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(cfg.data_dir))
        monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(cfg.cache_dir))
        monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(cfg.config_dir))
        runner = CliRunner()

        people_cli = runner.invoke(cli_app, ["people", "--json"])
        assert people_cli.exit_code == 0, people_cli.output
        people_json = json.loads(people_cli.output)
        assert people_json["stats"]["named_people"] == 2
        assert {p["name"] for p in people_json["people"]} == {"Evie", "Matt"}

        search_cli = runner.invoke(
            cli_app,
            [
                "search",
                "--mode",
                "keyword",
                "--person-id",
                str(evie_id),
                "--person-id",
                str(matt_id),
                "--json",
            ],
        )
        assert search_cli.exit_code == 0, search_cli.output
        search_json = json.loads(search_cli.output)
        assert {item["id"] for item in search_json["items"]} == {a_both}

        # Strict Immutability check: source files untouched (identical SHA-256 & mtime)
        for p, expected_hash in orig_hashes.items():
            assert hashlib.sha256(p.read_bytes()).hexdigest() == expected_hash
            assert p.stat().st_mtime_ns == orig_mtimes[p]
    finally:
        # Restore write permissions for tmp_path cleanup
        os.chmod(photos_dir, 0o755)
        for p in orig_hashes:
            if p.exists():
                os.chmod(p, 0o644)
        db.close()
