"""Mirrormere worker job handlers."""

from __future__ import annotations

from mirrormere.worker.handlers.book_exporter import (
    export_photo_book,
    extract_spread_palette,
)
from mirrormere.worker.handlers.bursts_dedup import (
    hamming_distance_64,
    recompute_duplicates_and_bursts,
)
from mirrormere.worker.handlers.cloud_gemini import (
    CloudImageResponse,
    CloudJsonResponse,
    CloudTransport,
    GoogleGenAITransport,
    apply_text_replacements,
    build_pseudonym_maps,
    execute_cloud_job,
    list_gemini_models,
    load_stripped_proxy_bytes,
    test_gemini_api_key,
)
from mirrormere.worker.handlers.embeddings import (
    DEFAULT_TEXT_EMBED_MODEL,
    EMBEDDING_DIM,
    embed_query_text,
    process_text_embed,
)
from mirrormere.worker.handlers.faces import (
    BUFFALO_L_MODEL_ID,
    DetectedFace,
    FaceEngine,
    ONNXFaceEngine,
    build_cpu_session_options,
    ensure_face_crop,
    evaluate_face_quality,
    process_face_detect,
    run_face_clustering,
)
from mirrormere.worker.handlers.geonames import resolve_asset_location
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.proxies import (
    PROXY_TIERS,
    compute_sharpness_score_from_bytes,
    ensure_proxy,
    evict_proxy_cache,
    generate_proxies_for_asset,
)
from mirrormere.worker.handlers.scanner import (
    LibraryWatcher,
    ScanSummary,
    compute_quick_hash_64,
    compute_sha256,
    ingest_single_path,
    reconcile_library,
)
from mirrormere.worker.handlers.trips import detect_trips
from mirrormere.worker.handlers.vlm_local import (
    VlmTransientError,
    probe_llama_server,
    process_vlm_tag,
)
from mirrormere.worker.handlers.xmp_exporter import (
    export_xmp_assets,
    render_xmp_xml,
    write_shadow_xmp,
)

__all__ = [
    "BUFFALO_L_MODEL_ID",
    "CloudImageResponse",
    "CloudJsonResponse",
    "CloudTransport",
    "DEFAULT_TEXT_EMBED_MODEL",
    "DetectedFace",
    "EMBEDDING_DIM",
    "ExifToolPool",
    "FaceEngine",
    "GoogleGenAITransport",
    "LibraryWatcher",
    "ONNXFaceEngine",
    "PROXY_TIERS",
    "ScanSummary",
    "VlmTransientError",
    "apply_text_replacements",
    "build_cpu_session_options",
    "build_pseudonym_maps",
    "compute_quick_hash_64",
    "compute_sha256",
    "compute_sharpness_score_from_bytes",
    "detect_trips",
    "embed_query_text",
    "ensure_face_crop",
    "ensure_proxy",
    "evaluate_face_quality",
    "evict_proxy_cache",
    "execute_cloud_job",
    "export_photo_book",
    "export_xmp_assets",
    "extract_metadata",
    "extract_spread_palette",
    "generate_proxies_for_asset",
    "hamming_distance_64",
    "ingest_single_path",
    "list_gemini_models",
    "load_stripped_proxy_bytes",
    "probe_llama_server",
    "process_face_detect",
    "process_text_embed",
    "process_vlm_tag",
    "recompute_duplicates_and_bursts",
    "reconcile_library",
    "render_xmp_xml",
    "resolve_asset_location",
    "run_face_clustering",
    "test_gemini_api_key",
    "write_shadow_xmp",
]
