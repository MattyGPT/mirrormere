"""Mirrormere worker job handlers."""

from __future__ import annotations

from mirrormere.worker.handlers.ask_agent import run_ask_agent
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
    OpenAICompatCloudTransport,
    apply_text_replacements,
    build_cloud_transport,
    build_pseudonym_maps,
    execute_cloud_job,
    list_cloud_models,
    list_gemini_models,
    load_stripped_face_crop_bytes,
    load_stripped_proxy_bytes,
    test_cloud_api_key,
    test_gemini_api_key,
)
from mirrormere.worker.handlers.edit_renderer import (
    append_mirrormere_software,
    apply_parametric_recipe_fullres,
    render_and_save_version,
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
from mirrormere.worker.handlers.gallery_exporter import (
    decrypt_gallery_envelope,
    encrypt_gallery_payload,
    export_static_web_gallery,
)
from mirrormere.worker.handlers.geonames import resolve_asset_location
from mirrormere.worker.handlers.luts import (
    ParsedCubeLut,
    apply_lut_to_rgb,
    list_available_luts,
    parse_cube_lut,
    save_custom_lut,
)
from mirrormere.worker.handlers.masking import (
    apply_local_masks_to_rgb,
    generate_asset_mask,
)
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.pets import (
    DetectedPet,
    PetEngine,
    is_pet_tag_list,
    process_pet_detect,
)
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
    is_sync_temp_filename,
    reconcile_library,
)
from mirrormere.worker.handlers.taste_profile import (
    compute_taste_profile,
    predict_personal_style,
)
from mirrormere.worker.handlers.trips import detect_trips
from mirrormere.worker.handlers.video_intel import (
    process_video_keyframes,
    process_video_transcribe,
)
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
    "DetectedPet",
    "EMBEDDING_DIM",
    "ExifToolPool",
    "FaceEngine",
    "GoogleGenAITransport",
    "OpenAICompatCloudTransport",
    "build_cloud_transport",
    "list_cloud_models",
    "test_cloud_api_key",
    "LibraryWatcher",
    "ONNXFaceEngine",
    "PROXY_TIERS",
    "ParsedCubeLut",
    "PetEngine",
    "ScanSummary",
    "VlmTransientError",
    "append_mirrormere_software",
    "apply_local_masks_to_rgb",
    "apply_lut_to_rgb",
    "apply_parametric_recipe_fullres",
    "apply_text_replacements",
    "build_cpu_session_options",
    "build_pseudonym_maps",
    "compute_quick_hash_64",
    "compute_sha256",
    "compute_sharpness_score_from_bytes",
    "compute_taste_profile",
    "decrypt_gallery_envelope",
    "detect_trips",
    "embed_query_text",
    "encrypt_gallery_payload",
    "ensure_face_crop",
    "ensure_proxy",
    "evaluate_face_quality",
    "evict_proxy_cache",
    "execute_cloud_job",
    "export_photo_book",
    "export_static_web_gallery",
    "export_xmp_assets",
    "extract_metadata",
    "extract_spread_palette",
    "generate_asset_mask",
    "generate_proxies_for_asset",
    "hamming_distance_64",
    "ingest_single_path",
    "is_pet_tag_list",
    "is_sync_temp_filename",
    "list_available_luts",
    "list_gemini_models",
    "load_stripped_face_crop_bytes",
    "load_stripped_proxy_bytes",
    "parse_cube_lut",
    "predict_personal_style",
    "probe_llama_server",
    "process_face_detect",
    "process_pet_detect",
    "process_text_embed",
    "process_video_keyframes",
    "process_video_transcribe",
    "process_vlm_tag",
    "recompute_duplicates_and_bursts",
    "reconcile_library",
    "render_and_save_version",
    "render_xmp_xml",
    "resolve_asset_location",
    "run_ask_agent",
    "run_face_clustering",
    "save_custom_lut",
    "test_gemini_api_key",
    "write_shadow_xmp",
]
