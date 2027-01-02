"""Opt-in dependency-free local stdio JSON-RPC 2.0 Model Context Protocol (MCP) server.

Strictly local stdio transport (zero listening TCP sockets). Defaults to safe read-only mode
(`allow_edits=False`); mutating catalog tools (`create_collection`, `apply_edit_recipe`,
`apply_preset_batch`, `queue_ai_denoise`) require explicit `--allow-edits` opt-in and
NEVER modify original photo files on disk.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import sys
from typing import Any, TextIO

from PIL import Image, ImageOps

from mirrormere import APP_NAME, __version__
from mirrormere import models_manager as mm
from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries import assets as assets_q
from mirrormere.db.queries import collections as cols_q
from mirrormere.db.queries import edits_cloud as edits_q
from mirrormere.db.queries import jobs as jobs_q
from mirrormere.db.queries import libraries as libs_q
from mirrormere.db.queries import search as search_q
from mirrormere.db.queries import settings as settings_q
from mirrormere.models import CollectionCreate, ParametricRecipe
from mirrormere.worker.handlers.proxies import ensure_proxy
from mirrormere.worker.handlers.sd_importer import detect_horizon_for_path

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2024-11-05"

_JSONRPC_PARSE_ERROR = -32700
_JSONRPC_INVALID_REQUEST = -32600
_JSONRPC_METHOD_NOT_FOUND = -32601
_JSONRPC_INVALID_PARAMS = -32602
_JSONRPC_INTERNAL_ERROR = -32603

MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "create_collection",
        "apply_edit_recipe",
        "apply_preset_batch",
        "queue_ai_denoise",
    }
)


def _tool_definitions(allow_edits: bool) -> list[dict[str, Any]]:
    edit_note = "" if allow_edits else " [Requires --allow-edits]"
    return [
        {
            "name": "catalog_status",
            "description": (
                "Return Mirrormere catalog overview: libraries, total active assets, "
                "pipeline counts, offline_mode, installed local AI models, and edit mode."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "search_photos",
            "description": (
                "Search the local Mirrormere photo catalog by keywords, semantic query, "
                "date range, country, or minimum star rating."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search text query."},
                    "mode": {
                        "type": "string",
                        "enum": ["keyword", "hybrid", "semantic"],
                        "default": "keyword",
                    },
                    "year_min": {"type": "integer"},
                    "year_max": {"type": "integer"},
                    "country": {"type": "string"},
                    "min_rating": {"type": "integer", "minimum": 0, "maximum": 5},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "get_photo_info",
            "description": (
                "Return full catalog metadata for a photo asset: EXIF camera/lens/ISO, "
                "location, VLM scene tags, faces, active parametric edit stack, and masks."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer", "minimum": 1},
                },
                "required": ["asset_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "get_photo_preview",
            "description": (
                "Return a resized EXIF-stripped WebP preview for a photo asset as base64 "
                "(default) or as a local cached preview file path."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer", "minimum": 1},
                    "max_edge": {"type": "integer", "minimum": 128, "maximum": 1600, "default": 768},
                    "return_base64": {"type": "boolean", "default": True},
                },
                "required": ["asset_id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_collections",
            "description": "List manual, smart, trip, or AI-curated photo collections.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["manual", "smart", "trip", "ai_curated"],
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "create_collection",
            "description": (
                f"Create a new manual or smart collection and optionally add asset IDs.{edit_note}"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 160},
                    "description": {"type": "string"},
                    "kind": {"type": "string", "enum": ["manual", "smart"], "default": "manual"},
                    "asset_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                    },
                    "smart_query_json": {"type": "string"},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_models",
            "description": (
                "List optional local AI models (denoise, masks, pets, vision), their SHA-256 "
                "digests, licenses, and local installation status."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["denoise", "masks", "pets", "vision"],
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "apply_edit_recipe",
            "description": (
                "Save a non-destructive parametric edit recipe into `asset_edit_stacks` "
                f"(NEVER modifies original files on disk).{edit_note}"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer", "minimum": 1},
                    "recipe": {"type": "object"},
                    "merge": {
                        "type": "boolean",
                        "default": True,
                        "description": "Merge supplied sliders onto existing active edit stack.",
                    },
                    "note": {"type": "string", "maxLength": 500},
                },
                "required": ["asset_id", "recipe"],
                "additionalProperties": False,
            },
        },
        {
            "name": "apply_preset_batch",
            "description": (
                "Apply a saved Edit Preset / House Style (or explicit recipe) non-destructively "
                f"across a batch of photo asset IDs.{edit_note}"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                        "minItems": 1,
                    },
                    "preset_id": {"type": "integer", "minimum": 1},
                    "preset_slug": {"type": "string"},
                    "house_style": {"type": "boolean", "default": False},
                    "recipe": {"type": "object"},
                    "note": {"type": "string", "maxLength": 500},
                },
                "required": ["asset_ids"],
                "additionalProperties": False,
            },
        },
        {
            "name": "queue_ai_denoise",
            "description": (
                f"Enqueue local RAW AI Denoise (`raw_ai_denoise`) jobs for one or more asset IDs.{edit_note}"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer", "minimum": 1},
                    "asset_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                    },
                    "model_id": {"type": "string", "default": "auto"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "detect_horizon",
            "description": (
                "Analyze a photo locally on CPU (0 MiB VRAM) and return the estimated "
                "horizon straighten angle (degrees CW, clamped to [-7, +7]) and confidence."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "asset_id": {"type": "integer", "minimum": 1},
                },
                "required": ["asset_id"],
                "additionalProperties": False,
            },
        },
    ]


class MirrormereMCPServer:
    """Dependency-free JSON-RPC 2.0 MCP server operating strictly over stdio."""

    def __init__(
        self,
        db: Database,
        config: BootstrapConfig,
        *,
        allow_edits: bool = False,
    ) -> None:
        self.db = db
        self.config = config
        self.allow_edits = bool(allow_edits)

    # ------------------------------------------------------------------
    # Tool implementations
    # ------------------------------------------------------------------

    def _tool_catalog_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        with self.db.read_conn() as conn:
            libs = libs_q.list_libraries(conn)
            pipeline = jobs_q.get_pipeline_status(conn)
            offline = settings_q.is_offline_mode(conn)
            total_assets = int(
                conn.execute(
                    "SELECT COUNT(*) FROM assets WHERE status = 'active' AND primary_asset_id IS NULL"
                ).fetchone()[0]
            )
            preset_count = int(conn.execute("SELECT COUNT(*) FROM edit_presets").fetchone()[0])
        models = mm.list_models(self.config.data_dir)
        installed_models = [m["id"] for m in models if m["installed"]]
        return {
            "app_name": APP_NAME,
            "version": __version__,
            "allow_edits": self.allow_edits,
            "offline_mode": offline,
            "total_assets": total_assets,
            "preset_count": preset_count,
            "libraries": [
                {
                    "id": lib.id,
                    "name": lib.name,
                    "root_path": lib.root_path,
                    "asset_count": lib.asset_count,
                    "is_available": lib.is_available,
                }
                for lib in libs
            ],
            "pipeline_counts": pipeline.counts.model_dump(),
            "installed_models": installed_models,
        }

    def _tool_search_photos(self, args: dict[str, Any]) -> dict[str, Any]:
        q_raw = str(args.get("query") or "").strip() or None
        mode = str(args.get("mode") or "keyword").strip().lower()
        if mode not in ("keyword", "hybrid", "semantic"):
            raise ValueError("mode must be one of: keyword, hybrid, semantic")
        limit = max(1, min(100, int(args.get("limit", 20))))
        year_min = int(args["year_min"]) if args.get("year_min") is not None else None
        year_max = int(args["year_max"]) if args.get("year_max") is not None else None
        country = str(args["country"]).strip() if args.get("country") else None
        min_rating = int(args["min_rating"]) if args.get("min_rating") is not None else None

        query_vector: bytes | None = None
        if q_raw and mode in ("hybrid", "semantic"):
            try:
                from mirrormere.worker.handlers.embeddings import embed_query_text

                query_vector = embed_query_text(q_raw)
            except Exception:
                query_vector = None
                if mode == "semantic":
                    mode = "keyword"

        with self.db.read_conn() as conn:
            res = search_q.hybrid_search(
                conn,
                q=q_raw,
                mode=mode,
                query_vector=query_vector,
                year_min=year_min,
                year_max=year_max,
                country=country,
                min_rating=min_rating,
                limit=limit,
            )
        return {
            "mode": res.mode,
            "total_count": res.total_count,
            "query_ms": res.query_ms,
            "items": [
                {
                    "id": it.id,
                    "filename": it.filename,
                    "rel_path": it.rel_path,
                    "captured_at": it.captured_at,
                    "rating": it.rating,
                    "flag": it.flag,
                    "location_short": it.location_short,
                    "scene_summary": it.scene_summary,
                    "score": round(float(it.score), 4),
                }
                for it in res.items
            ],
        }

    def _tool_get_photo_info(self, args: dict[str, Any]) -> dict[str, Any]:
        asset_id = int(args["asset_id"])
        with self.db.read_conn() as conn:
            detail = assets_q.get_asset_detail(conn, asset_id)
        if detail is None:
            raise LookupError(f"Asset {asset_id} not found")
        return detail.model_dump()

    def _tool_get_photo_preview(
        self, args: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        asset_id = int(args["asset_id"])
        max_edge = max(128, min(1600, int(args.get("max_edge", 768))))
        return_base64 = bool(args.get("return_base64", True))

        with self.db.read_conn() as conn:
            row = conn.execute(
                "SELECT id FROM assets WHERE id = ? AND status = 'active'",
                (asset_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Asset {asset_id} not found")

        tier = "vlm_1024" if max_edge > 640 else "grid_640"
        proxy_path = ensure_proxy(self.db, self.config, asset_id, tier)

        with Image.open(proxy_path) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            if max(rgb.width, rgb.height) > max_edge:
                rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            width, height = rgb.size
            if not return_base64:
                meta = {
                    "asset_id": asset_id,
                    "path": str(proxy_path),
                    "mime_type": "image/webp",
                    "width": width,
                    "height": height,
                }
                return meta, None

            buf = io.BytesIO()
            rgb.save(buf, format="WEBP", quality=82, method=4)
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")

        meta = {
            "asset_id": asset_id,
            "mime_type": "image/webp",
            "width": width,
            "height": height,
            "byte_size": len(buf.getvalue()),
            "base64_webp": encoded,
        }
        image_block = {
            "type": "image",
            "data": encoded,
            "mimeType": "image/webp",
        }
        return meta, image_block

    def _tool_list_collections(self, args: dict[str, Any]) -> dict[str, Any]:
        kind = str(args["kind"]).strip() if args.get("kind") else None
        with self.db.read_conn() as conn:
            cols = cols_q.list_collections(conn, kind=kind)
        return {"collections": [c.model_dump() for c in cols]}

    def _tool_create_collection(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("Collection name must be non-empty")
        kind = str(args.get("kind") or "manual").strip()
        if kind not in ("manual", "smart"):
            raise ValueError("Collection kind must be 'manual' or 'smart'")
        description = str(args["description"]).strip() if args.get("description") else None
        smart_query_json = (
            str(args["smart_query_json"]) if args.get("smart_query_json") is not None else None
        )
        asset_ids = [int(a) for a in (args.get("asset_ids") or [])]

        with self.db.write_tx() as conn:
            created = cols_q.create_collection(
                conn,
                CollectionCreate(
                    name=name,
                    description=description,
                    kind=kind,  # type: ignore[arg-type]
                    smart_query_json=smart_query_json,
                ),
            )
            added = 0
            if kind == "manual" and asset_ids:
                added = cols_q.add_collection_items(conn, created.id, asset_ids)
                refreshed = cols_q.get_collection(conn, created.id)
                if refreshed is not None:
                    created = refreshed

        out = created.model_dump()
        out["added_assets"] = added
        return out

    def _tool_list_models(self, args: dict[str, Any]) -> dict[str, Any]:
        category = str(args["category"]).strip() if args.get("category") else None
        models = mm.list_models(self.config.data_dir, category=category)
        with self.db.read_conn() as conn:
            offline = settings_q.is_offline_mode(conn)
        return {"offline_mode": offline, "models": models}

    def _tool_apply_edit_recipe(self, args: dict[str, Any]) -> dict[str, Any]:
        asset_id = int(args["asset_id"])
        raw_recipe = args.get("recipe")
        if not isinstance(raw_recipe, dict):
            raise ValueError("recipe must be a JSON object of ParametricRecipe fields")
        merge = bool(args.get("merge", True))
        note = str(args.get("note") or "MCP edit recipe").strip()[:500]

        with self.db.write_tx() as conn:
            if merge:
                existing = edits_q.get_active_edit_stack(conn, asset_id)
                base_dict = existing.recipe.model_dump() if existing is not None else {}
                base_dict.update(raw_recipe)
                validated = ParametricRecipe.model_validate(base_dict)
            else:
                validated = ParametricRecipe.model_validate(raw_recipe)

            stack = edits_q.save_edit_stack(
                conn,
                asset_id,
                validated,
                source="user",
                note=note,
            )
        return {
            "non_destructive": True,
            "edit_stack": stack.model_dump(),
        }

    def _tool_apply_preset_batch(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_ids = args.get("asset_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("asset_ids must be a non-empty list of integers")
        asset_ids = list(dict.fromkeys(int(a) for a in raw_ids))

        preset_id = int(args["preset_id"]) if args.get("preset_id") is not None else None
        preset_slug = str(args["preset_slug"]).strip() if args.get("preset_slug") else None
        house_style = bool(args.get("house_style", False))
        inline_recipe = args.get("recipe")
        note_override = str(args["note"]).strip()[:500] if args.get("note") else None

        with self.db.write_tx() as conn:
            if preset_id is not None:
                row = conn.execute(
                    "SELECT name, recipe_json FROM edit_presets WHERE id = ?",
                    (preset_id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Edit preset id={preset_id} not found")
                preset_name = str(row["name"])
                recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
            elif preset_slug:
                row = conn.execute(
                    "SELECT name, recipe_json FROM edit_presets WHERE slug = ?",
                    (preset_slug,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"Edit preset slug={preset_slug!r} not found")
                preset_name = str(row["name"])
                recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
            elif house_style:
                row = conn.execute(
                    """
                    SELECT name, recipe_json FROM edit_presets
                    WHERE is_house_style = 1
                    ORDER BY updated_at DESC, id DESC
                    LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    raise LookupError("No House Style preset is currently configured")
                preset_name = str(row["name"])
                recipe = ParametricRecipe.model_validate_json(str(row["recipe_json"]))
            elif isinstance(inline_recipe, dict):
                preset_name = "Custom Batch Recipe"
                recipe = ParametricRecipe.model_validate(inline_recipe)
            else:
                raise ValueError(
                    "Provide one of preset_id, preset_slug, house_style=true, or recipe"
                )

            applied_ids: list[int] = []
            missing_ids: list[int] = []
            note = note_override or f"MCP preset: {preset_name}"
            for aid in asset_ids:
                try:
                    edits_q.save_edit_stack(conn, aid, recipe, source="preset", note=note)
                    applied_ids.append(aid)
                except ValueError:
                    missing_ids.append(aid)

        return {
            "preset_name": preset_name,
            "applied_count": len(applied_ids),
            "applied_asset_ids": applied_ids,
            "missing_asset_ids": missing_ids,
        }

    def _tool_queue_ai_denoise(self, args: dict[str, Any]) -> dict[str, Any]:
        ids: list[int] = []
        if args.get("asset_id") is not None:
            ids.append(int(args["asset_id"]))
        if isinstance(args.get("asset_ids"), list):
            ids.extend(int(a) for a in args["asset_ids"])
        unique_ids = list(dict.fromkeys(ids))
        if not unique_ids:
            raise ValueError("Provide asset_id or non-empty asset_ids")
        model_id = str(args.get("model_id") or "auto").strip() or "auto"

        queued: list[dict[str, Any]] = []
        missing: list[int] = []
        with self.db.write_tx() as conn:
            for aid in unique_ids:
                exists = conn.execute(
                    "SELECT id FROM assets WHERE id = ? AND status = 'active'",
                    (aid,),
                ).fetchone()
                if exists is None:
                    missing.append(aid)
                    continue
                jid, created = jobs_q.enqueue_job(
                    conn,
                    lane="thumbs",
                    job_type="raw_ai_denoise",
                    dedupe_key=f"raw_ai_denoise:{aid}",
                    priority=50,
                    asset_id=aid,
                    payload={
                        "asset_id": aid,
                        "model_id": None if model_id == "auto" else model_id,
                        "device": "auto",
                        "source": "mcp",
                    },
                )
                queued.append({"asset_id": aid, "job_id": int(jid), "created": bool(created)})

        return {
            "model_id": model_id,
            "queued_count": len(queued),
            "jobs": queued,
            "missing_asset_ids": missing,
        }

    def _tool_detect_horizon(self, args: dict[str, Any]) -> dict[str, Any]:
        asset_id = int(args["asset_id"])
        with self.db.read_conn() as conn:
            row = conn.execute(
                "SELECT id FROM assets WHERE id = ? AND status = 'active'",
                (asset_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Asset {asset_id} not found")

        proxy_path = ensure_proxy(self.db, self.config, asset_id, "grid_640")
        res = detect_horizon_for_path(proxy_path)
        return {
            "asset_id": asset_id,
            "angle_deg": res.angle_deg,
            "confidence": res.confidence,
            "line_count": res.line_count,
            "engine": res.engine,
        }

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 Dispatcher
    # ------------------------------------------------------------------

    def _dispatch_tool_call(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("tools/call requires a non-empty string 'name'")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ValueError("tools/call 'arguments' must be an object")

        if tool_name in MUTATING_TOOLS and not self.allow_edits:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "error": "edit_mode_disabled",
                                "message": (
                                    f"Tool {tool_name!r} is disabled in read-only safe mode. "
                                    "Restart `mirrormere mcp --allow-edits` to opt into catalog writes."
                                ),
                            }
                        ),
                    }
                ],
                "isError": True,
            }

        handlers: dict[str, Any] = {
            "catalog_status": self._tool_catalog_status,
            "search_photos": self._tool_search_photos,
            "get_photo_info": self._tool_get_photo_info,
            "list_collections": self._tool_list_collections,
            "create_collection": self._tool_create_collection,
            "list_models": self._tool_list_models,
            "apply_edit_recipe": self._tool_apply_edit_recipe,
            "apply_preset_batch": self._tool_apply_preset_batch,
            "queue_ai_denoise": self._tool_queue_ai_denoise,
            "detect_horizon": self._tool_detect_horizon,
        }

        try:
            if tool_name == "get_photo_preview":
                meta, img_block = self._tool_get_photo_preview(arguments)
                content: list[dict[str, Any]] = [
                    {"type": "text", "text": json.dumps(meta, ensure_ascii=False)}
                ]
                if img_block is not None:
                    content.append(img_block)
                return {"content": content, "isError": False}

            fn = handlers.get(tool_name)
            if fn is None:
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"error": "unknown_tool", "message": f"Unknown tool: {tool_name}"}),
                        }
                    ],
                    "isError": True,
                }

            result = fn(arguments)
            return {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            }
        except (ValueError, KeyError, LookupError, FileNotFoundError) as exc:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"error": type(exc).__name__, "message": str(exc)}),
                    }
                ],
                "isError": True,
            }

    def handle_request(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 request/notification; return response dict or None."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {"code": _JSONRPC_INVALID_REQUEST, "message": "Invalid JSON-RPC 2.0 request"},
            }

        req_id = message.get("id")
        is_notification = "id" not in message
        method = message.get("method")
        params = message.get("params") or {}

        if not isinstance(method, str) or not method:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": _JSONRPC_INVALID_REQUEST, "message": "Missing method"},
            }

        # Notifications do not receive responses per JSON-RPC 2.0
        if method.startswith("notifications/"):
            return None

        if not isinstance(params, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": _JSONRPC_INVALID_PARAMS, "message": "params must be an object"},
            }

        try:
            if method == "initialize":
                client_proto = params.get("protocolVersion")
                proto = str(client_proto) if isinstance(client_proto, str) and client_proto else MCP_PROTOCOL_VERSION
                result: dict[str, Any] = {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "mirrormere",
                        "version": __version__,
                    },
                    "instructions": (
                        "Mirrormere local photo catalog MCP server "
                        + ("(edits enabled; non-destructive only)." if self.allow_edits else "(read-only safe mode).")
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": _tool_definitions(self.allow_edits)}
            elif method == "tools/call":
                result = self._dispatch_tool_call(params)
            else:
                if is_notification:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": _JSONRPC_METHOD_NOT_FOUND,
                        "message": f"Method not found: {method}",
                    },
                }

            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except ValueError as exc:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": _JSONRPC_INVALID_PARAMS, "message": str(exc)},
            }
        except Exception as exc:
            logger.exception("Unhandled MCP error for method %s", method)
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": _JSONRPC_INTERNAL_ERROR, "message": str(exc)},
            }

    def serve_stdio(
        self,
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
    ) -> None:
        """Serve newline-delimited (or Content-Length framed) JSON-RPC 2.0 MCP over stdio."""
        reader = in_stream if in_stream is not None else sys.stdin
        writer = out_stream if out_stream is not None else sys.stdout

        while True:
            line = reader.readline()
            if not line:
                break
            stripped = line.strip()
            if not stripped:
                continue

            # Optional LSP-style Content-Length framing support alongside standard NDJSON
            if stripped.lower().startswith("content-length:"):
                try:
                    length = int(stripped.split(":", 1)[1].strip())
                except ValueError:
                    self._write_response(
                        writer,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": _JSONRPC_PARSE_ERROR, "message": "Invalid Content-Length"},
                        },
                    )
                    continue
                # Consume header terminator blank line
                while True:
                    hdr = reader.readline()
                    if not hdr or hdr.strip() == "":
                        break
                payload_text = reader.read(length)
            else:
                payload_text = stripped

            try:
                decoded = json.loads(payload_text)
            except json.JSONDecodeError as exc:
                self._write_response(
                    writer,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": _JSONRPC_PARSE_ERROR, "message": f"JSON parse error: {exc}"},
                    },
                )
                continue

            response = self.handle_request(decoded)
            if response is not None:
                self._write_response(writer, response)

    @staticmethod
    def _write_response(writer: TextIO, payload: dict[str, Any]) -> None:
        writer.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
        writer.flush()


def run_stdio_mcp_server(
    db: Database,
    config: BootstrapConfig,
    *,
    allow_edits: bool = False,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> None:
    """Convenience entrypoint to run Mirrormere's local stdio MCP server."""
    server = MirrormereMCPServer(db, config, allow_edits=allow_edits)
    server.serve_stdio(in_stream=in_stream, out_stream=out_stream)
