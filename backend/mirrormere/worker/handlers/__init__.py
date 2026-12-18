"""Mirrormere worker job handlers."""

from __future__ import annotations

from mirrormere.worker.handlers.geonames import resolve_asset_location
from mirrormere.worker.handlers.metadata import ExifToolPool, extract_metadata
from mirrormere.worker.handlers.proxies import (
    PROXY_TIERS,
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
from mirrormere.worker.handlers.vlm_local import (
    VlmTransientError,
    probe_llama_server,
    process_vlm_tag,
)

__all__ = [
    "ExifToolPool",
    "LibraryWatcher",
    "PROXY_TIERS",
    "ScanSummary",
    "VlmTransientError",
    "compute_quick_hash_64",
    "compute_sha256",
    "ensure_proxy",
    "evict_proxy_cache",
    "extract_metadata",
    "generate_proxies_for_asset",
    "ingest_single_path",
    "probe_llama_server",
    "process_vlm_tag",
    "reconcile_library",
    "resolve_asset_location",
]
