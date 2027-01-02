"""Comprehensive Milestone 4 tests for Edits, XMP Export, 5-Layer Cloud Guardrails, Variants & CLI."""

from __future__ import annotations

import hashlib
import io
import json
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from typer.testing import CliRunner

from mirrormere.api.app import create_app
from mirrormere.api.security import CSRF_HEADER
from mirrormere.cli import app as cli_app
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.models import ParametricRecipe
from mirrormere.worker.handlers.cloud_gemini import CloudImageResponse, CloudJsonResponse


class _FakeCloudTransport:
    """Deterministic offline CloudTransport stub for API tests."""

    def __init__(self) -> None:
        buf = io.BytesIO()
        Image.new("RGBA", (256, 192), color=(30, 180, 120, 255)).save(buf, format="PNG")
        self.png_bytes = buf.getvalue()
        self.cleanup_calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        model_id: str,
        prompt: str,
        images: list[tuple[bytes, str]],
        response_schema: dict[str, Any],
    ) -> CloudJsonResponse:
        return CloudJsonResponse(
            data={
                "parametric": {
                    "title": "Balanced light",
                    "rationale": "Gentle exposure lift",
                    "recipe": {"exposure_ev": 0.4, "contrast": 12},
                },
                "distractions": [],
            },
            input_tokens=1100,
            output_tokens=220,
        )

    def generate_image_cleanup(
        self,
        model_id: str,
        instruction: str,
        image_bytes: bytes,
        mime_type: str,
        output_resolution: str,
    ) -> CloudImageResponse:
        self.cleanup_calls.append(
            {
                "model_id": model_id,
                "instruction": instruction,
                "image_len": len(image_bytes),
                "mime_type": mime_type,
                "output_resolution": output_resolution,
            }
        )
        return CloudImageResponse(
            png_bytes=self.png_bytes,
            width=256,
            height=192,
            input_tokens=1400,
            output_tokens=120,
        )

    def list_models(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "gemini-4-neon",
                "display_name": "Gemini 4 Neon",
                "supports_vision": True,
                "supports_image_gen": False,
            },
            {
                "id": "gemini-nano-banana-3",
                "display_name": "Nano Banana 3",
                "supports_vision": True,
                "supports_image_gen": True,
            },
        ]

    def test_key(self) -> tuple[bool, str]:
        return True, "Gemini API key verified (2 models accessible)."


def _make_m4_app(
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
        theme_dir=tmp_path / "no-omarchy-theme",
        enable_theme_watcher=False,
        allow_hyprctl=False,
        use_keyring=False,
        probe_llama_in_status=False,
        cloud_transport=cloud_transport,
    )
    return app, cfg, db


def _seed_photo_library(db: Database, photos_dir: Path) -> tuple[int, int, Path]:
    photos_dir.mkdir(parents=True, exist_ok=True)
    img_path = photos_dir / "sunset.jpg"
    Image.new("RGB", (800, 600), color=(210, 120, 60)).save(img_path, format="JPEG", quality=92)
    file_size = img_path.stat().st_size

    with db.write_tx() as conn:
        lib_id = int(
            conn.execute(
                "INSERT INTO libraries (name, root_path) VALUES (?, ?) RETURNING id",
                ("Trips", str(photos_dir.resolve())),
            ).fetchone()["id"]
        )
        asset_id = int(
            conn.execute(
                """
                INSERT INTO assets (
                    library_id, rel_path, dir_path, filename, stem, ext,
                    media_type, mime_type, file_size, mtime_ns,
                    width, height, aspect_ratio,
                    captured_at_utc, captured_year, captured_month, captured_day,
                    rating, flag, user_caption
                )
                VALUES (?, 'sunset.jpg', '', 'sunset.jpg', 'sunset', 'jpg',
                        'photo', 'image/jpeg', ?, 1700000000000000000,
                        800, 600, 1.3333, '2025-08-14T19:30:00Z', 2025, 8, 14,
                        4, 'pick', 'Alps sunset')
                RETURNING id
                """,
                (lib_id, file_size),
            ).fetchone()["id"]
        )
        assets_q.sync_asset_search_doc(conn, asset_id)
    return lib_id, asset_id, img_path


def test_edits_shadow_xmp_proposals_export_and_csrf(tmp_path: Path) -> None:
    app, cfg, db = _make_m4_app(tmp_path)
    photos_dir = tmp_path / "photos_src"
    lib_id, asset_id, img_path = _seed_photo_library(db, photos_dir)

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. CSRF enforcement on mutating M4 endpoints
            assert (
                client.put(
                    f"/api/assets/{asset_id}/edits",
                    json={"recipe": {"exposure_ev": 0.5}},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/xmp/export",
                    json={"asset_ids": [asset_id], "mode": "export_bundle"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/cloud/approve",
                    json={
                        "operation_type": "cloud_edit_propose",
                        "asset_ids": [asset_id],
                        "user_confirmed": True,
                    },
                ).status_code
                == 403
            )
            assert (
                client.patch(
                    f"/api/libraries/{lib_id}",
                    json={"allow_in_place_xmp": True},
                ).status_code
                == 403
            )

            # 2. Save parametric edit -> renders shadow XMP in DATA_DIR/sidecars/
            saved = client.put(
                f"/api/assets/{asset_id}/edits",
                json={
                    "recipe": {
                        "exposure_ev": 0.65,
                        "contrast": 15,
                        "straighten_deg": -1.5,
                    },
                    "note": "Warm lift",
                },
                headers=headers,
            )
            assert saved.status_code == 200
            sdata = saved.json()
            assert sdata["version"] == 1
            assert sdata["is_active"] is True
            assert sdata["shadow_xmp_rel_path"] is not None
            assert (cfg.sidecars_dir / sdata["shadow_xmp_rel_path"]).is_file()

            edits_state = client.get(f"/api/assets/{asset_id}/edits")
            assert edits_state.status_code == 200
            assert edits_state.json()["shadow_xmp_exists"] is True
            assert edits_state.json()["active_stack"]["version"] == 1

            # 3. Revert to original (version=None)
            rev = client.post(
                f"/api/assets/{asset_id}/edits/revert",
                json={"version": None},
                headers=headers,
            )
            assert rev.status_code == 200
            assert rev.json()["active_stack"] is None

            # 4. Seed two proposals -> accept parametric, reject cleanup
            with db.write_tx() as conn:
                p_param = edits_q.create_edit_proposal(
                    conn,
                    asset_id=asset_id,
                    track="parametric",
                    source="preset",
                    title="Crisp contrast",
                    rationale="Subtle highlight recovery",
                    recipe=ParametricRecipe(exposure_ev=0.35, highlights=-20),
                )
                p_clean = edits_q.create_edit_proposal(
                    conn,
                    asset_id=asset_id,
                    track="generative_cleanup",
                    source="preset",
                    title="Remove power line",
                    cleanup_instruction="Remove overhead wire",
                )

            acc = client.post(f"/api/edits/proposals/{p_param.id}/accept", headers=headers)
            assert acc.status_code == 200
            assert acc.json()["proposal"]["status"] == "accepted"
            assert acc.json()["active_stack"]["version"] == 2

            rej = client.post(f"/api/edits/proposals/{p_clean.id}/reject", headers=headers)
            assert rej.status_code == 200
            assert rej.json()["proposal"]["status"] == "rejected"

            # 5. XMP export: export_bundle succeeds on read-only source; in_place blocked until unlocked
            photos_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
            try:
                bundle_dir = tmp_path / "xmp_bundle"
                exp = client.post(
                    "/api/xmp/export",
                    json={
                        "asset_ids": [asset_id],
                        "mode": "export_bundle",
                        "output_dir": str(bundle_dir),
                    },
                    headers=headers,
                )
                assert exp.status_code == 200
                assert exp.json()["exported_count"] == 1
                assert (bundle_dir / "sunset.xmp").is_file()
                assert not (photos_dir / "sunset.xmp").exists()

                # Locked in_place refused with 403
                locked = client.post(
                    "/api/xmp/export",
                    json={
                        "asset_ids": [asset_id],
                        "mode": "in_place",
                        "confirm_in_place": True,
                    },
                    headers=headers,
                )
                assert locked.status_code == 403
            finally:
                photos_dir.chmod(stat.S_IRWXU)

            # Unlock library allow_in_place_xmp -> in_place with confirm_in_place=True succeeds
            unlock = client.patch(
                f"/api/libraries/{lib_id}",
                json={"allow_in_place_xmp": True},
                headers=headers,
            )
            assert unlock.status_code == 200
            assert unlock.json()["allow_in_place_xmp"] is True

            inplace = client.post(
                "/api/xmp/export",
                json={
                    "asset_ids": [asset_id],
                    "mode": "in_place",
                    "confirm_in_place": True,
                },
                headers=headers,
            )
            assert inplace.status_code == 200
            assert (photos_dir / "sunset.xmp").is_file()
            assert img_path.is_file()
    finally:
        db.close()


def test_cloud_guardrails_nano_banana_variant_ledger_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIRRORMERE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MIRRORMERE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MIRRORMERE_CONFIG_DIR", str(tmp_path / "config"))

    transport = _FakeCloudTransport()
    app, _, db = _make_m4_app(tmp_path, cloud_transport=transport)
    _, asset_id, img_path = _seed_photo_library(db, tmp_path / "photos_cloud")
    orig_sha = hashlib.sha256(img_path.read_bytes()).hexdigest()

    try:
        with TestClient(app) as client:
            csrf = client.get("/api/bootstrap").json()["csrf_token"]
            headers = {CSRF_HEADER: csrf}

            # 1. Estimate before key configured
            est = client.post(
                "/api/cloud/estimate",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "output_resolution": "2K",
                    "instruction": "Remove utility pole",
                },
                headers=headers,
            )
            assert est.status_code == 200
            est_data = est.json()
            assert est_data["model_id"] == "gemini-nano-banana-3"
            assert est_data["exif_stripped"] is True
            assert est_data["api_key_configured"] is False
            assert est_data["estimated_cost_usd"] > 0

            # 2. Approval blocked without API key
            no_key = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "output_resolution": "2K",
                    "instruction": "Remove utility pole",
                    "user_confirmed": True,
                },
                headers=headers,
            )
            assert no_key.status_code == 400
            assert "CLOUD_API_KEY_MISSING" in no_key.text

            # 3. Configure Gemini API key (write-only)
            put_k = client.put(
                "/api/settings/secrets/gemini-api-key",
                json={"api_key": "AIzaTestCloudGuardrailKey1234"},
                headers=headers,
            )
            assert put_k.status_code == 200
            assert "AIzaTestCloudGuardrailKey1234" not in put_k.text

            # 4. Offline mode blocks approve, test-key, and models/refresh with 403
            client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "true"}},
                headers=headers,
            )
            assert (
                client.post(
                    "/api/cloud/approve",
                    json={
                        "operation_type": "cloud_cleanup_nano",
                        "asset_ids": [asset_id],
                        "user_confirmed": True,
                    },
                    headers=headers,
                ).status_code
                == 403
            )
            assert client.post("/api/cloud/models/refresh", headers=headers).status_code == 403
            assert (
                client.post("/api/settings/secrets/gemini-api-key/test", headers=headers).status_code
                == 403
            )

            # Turn offline mode off
            client.patch(
                "/api/settings",
                json={"updates": {"offline_mode": "false"}},
                headers=headers,
            )

            # 5. Test key & refresh models work with mocked transport
            tested = client.post("/api/settings/secrets/gemini-api-key/test", headers=headers)
            assert tested.status_code == 200
            assert tested.json()["valid"] is True

            refreshed = client.post("/api/cloud/models/refresh", headers=headers)
            assert refreshed.status_code == 200
            assert len(refreshed.json()["models"]) == 2

            # 6. Approved sync_execute=True runs Nano Banana 3, writes variant PNG, updates ledger
            approved = client.post(
                "/api/cloud/approve",
                json={
                    "operation_type": "cloud_cleanup_nano",
                    "asset_ids": [asset_id],
                    "output_resolution": "2K",
                    "instruction": "Remove utility pole",
                    "user_confirmed": True,
                    "sync_execute": True,
                },
                headers=headers,
            )
            assert approved.status_code == 200
            assert approved.json()["status"] == "consumed"
            assert len(transport.cleanup_calls) == 1

            # Verify variant saved and served via GET /media/variant/{id}
            edits_after = client.get(f"/api/assets/{asset_id}/edits").json()
            assert len(edits_after["variants"]) == 1
            variant = edits_after["variants"][0]
            assert variant["variant_url"] == f"/media/variant/{variant['id']}"

            var_resp = client.get(variant["variant_url"])
            assert var_resp.status_code == 200
            assert var_resp.headers["content-type"].startswith("image/png")
            assert "private" in var_resp.headers["cache-control"]
            assert "public" not in var_resp.headers["cache-control"]
            assert var_resp.content == transport.png_bytes

            # Original file untouched
            assert hashlib.sha256(img_path.read_bytes()).hexdigest() == orig_sha

            # Spend ledger recorded the call
            ledger = client.get("/api/cloud/ledger?limit=20").json()
            assert ledger["total_calls"] == 1
            assert ledger["monthly_spent_usd"] > 0
            assert ledger["entries"][0]["model_id"] == "gemini-nano-banana-3"
    finally:
        db.close()

    # 7. CLI: mirrormere spend --json & mirrormere export-xmp --json
    runner = CliRunner()
    spend_res = runner.invoke(cli_app, ["spend", "--json"])
    assert spend_res.exit_code == 0, spend_res.output
    spend_json = json.loads(spend_res.output)
    assert spend_json["total_calls"] == 1
    assert spend_json["monthly_spent_usd"] > 0

    cli_out = tmp_path / "cli_xmp_out"
    xmp_res = runner.invoke(
        cli_app,
        [
            "export-xmp",
            str(asset_id),
            "--mode",
            "export_bundle",
            "--output",
            str(cli_out),
            "--json",
        ],
    )
    assert xmp_res.exit_code == 0, xmp_res.output
    xmp_json = json.loads(xmp_res.output)
    assert xmp_json["exported_count"] == 1
    assert (cli_out / "sunset.xmp").is_file()
