"""Built-in procedural Film 3D LUTs, Adobe .cube parser/storage, and fast vectorized trilinear engine."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from mirrormere.models import LutInfoOut

logger = logging.getLogger(__name__)

_BUILTIN_LUT_SIZE = 17
_MAX_CUBE_SIZE = 65
_SAFE_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SAFE_LUT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}$")


@dataclass(frozen=True, slots=True)
class ParsedCubeLut:
    """In-memory 3D LUT normalized into (R, G, B, 3) float32 table with flattened view."""

    size: int
    domain_min: np.ndarray  # float32[3]
    domain_max: np.ndarray  # float32[3]
    table: np.ndarray  # float32[N, N, N, 3] indexed as [r, g, b, c]
    flat_table: np.ndarray  # float32[N*N*N, 3] C-contiguous
    title: str | None = None


_BUILTIN_META: tuple[LutInfoOut, ...] = (
    LutInfoOut(
        id="film_portra_subtle",
        name="Warm Portra",
        description="Restrained golden highlights, natural skin warmth, and gently lifted matte blacks.",
        category="color_negative",
        is_builtin=True,
        preview_swatches=["#D8A47F", "#E8C59E", "#7B8C7A", "#3A2F2B"],
    ),
    LutInfoOut(
        id="film_classic_chrome",
        name="Classic Chrome",
        description="Documentary muted midtones, cool slate skies, and controlled editorial shadow depth.",
        category="documentary",
        is_builtin=True,
        preview_swatches=["#5C7C8A", "#A67B5B", "#6D7A63", "#23282D"],
    ),
    LutInfoOut(
        id="film_trix_bw",
        name="Crisp Tri-X B&W",
        description="Classic panchromatic monochrome with rich silver-gelatin contrast and smooth highlight roll-off.",
        category="monochrome",
        is_builtin=True,
        preview_swatches=["#18181A", "#525256", "#A4A4A8", "#ECECE8"],
    ),
    LutInfoOut(
        id="film_cinestill_night",
        name="Night Tungsten",
        description="Cool tungsten-balanced shadows with warm amber highlights for evening and street photography.",
        category="tungsten",
        is_builtin=True,
        preview_swatches=["#1E3A4C", "#365B6D", "#D97A4A", "#F2C185"],
    ),
)

_BUILTIN_META_BY_ID: dict[str, LutInfoOut] = {item.id: item for item in _BUILTIN_META}

_LUT_CACHE_LOCK = threading.Lock()
_BUILTIN_LUT_CACHE: dict[str, ParsedCubeLut] = {}
_CUSTOM_LUT_CACHE: dict[tuple[str, int], ParsedCubeLut] = {}


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / max(edge1 - edge0, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _s_curve(x: np.ndarray, amount: float) -> np.ndarray:
    """Apply a gentle symmetric S-curve contrast around 0.5."""
    s = x * x * (3.0 - 2.0 * x)
    return np.clip(x * (1.0 - amount) + s * amount, 0.0, 1.0)


def _make_identity_grid(size: int = _BUILTIN_LUT_SIZE) -> np.ndarray:
    axis = np.linspace(0.0, 1.0, size, dtype=np.float32)
    rr, gg, bb = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.stack([rr, gg, bb], axis=-1).astype(np.float32, copy=False)


def _build_builtin_lut(lut_id: str) -> ParsedCubeLut:
    grid = _make_identity_grid(_BUILTIN_LUT_SIZE)
    r = grid[..., 0]
    g = grid[..., 1]
    b = grid[..., 2]
    luma = 0.299 * r + 0.587 * g + 0.114 * b

    if lut_id == "film_portra_subtle":
        # Gently lifted matte toe + soft shoulder roll-off + warm peach highlights
        out_r = _s_curve(r, 0.16) * 0.965 + 0.024
        out_g = _s_curve(g, 0.14) * 0.960 + 0.020
        out_b = _s_curve(b, 0.12) * 0.935 + 0.026
        hi_mask = _smoothstep(0.45, 1.0, luma)
        out_r = out_r + hi_mask * 0.025
        out_g = out_g + hi_mask * 0.012
        out_b = out_b - hi_mask * 0.018
        # Subtle saturation restraint (-6%)
        out_luma = 0.299 * out_r + 0.587 * out_g + 0.114 * out_b
        out_r = out_luma + (out_r - out_luma) * 0.94
        out_g = out_luma + (out_g - out_luma) * 0.94
        out_b = out_luma + (out_b - out_luma) * 0.94
        table = np.stack([out_r, out_g, out_b], axis=-1)

    elif lut_id == "film_classic_chrome":
        # Deeper shadow toe, desaturated documentary midtones, cool cyan-slate skies
        out_r = _s_curve(r, 0.28) * 0.96 + 0.010
        out_g = _s_curve(g, 0.26) * 0.97 + 0.012
        out_b = _s_curve(b, 0.24) * 0.98 + 0.016
        out_luma = 0.299 * out_r + 0.587 * out_g + 0.114 * out_b
        # Muted chroma (-24%)
        out_r = out_luma + (out_r - out_luma) * 0.76
        out_g = out_luma + (out_g - out_luma) * 0.78
        out_b = out_luma + (out_b - out_luma) * 0.80
        # Slight cyan shift in blues/highlights
        blue_dom = np.clip(b - np.maximum(r, g), 0.0, 1.0)
        out_g = out_g + blue_dom * 0.045
        out_r = out_r - blue_dom * 0.030
        table = np.stack([out_r, out_g, out_b], axis=-1)

    elif lut_id == "film_trix_bw":
        # Panchromatic monochrome with mild orange-filter skin separation & crisp S-curve
        mono = np.clip(0.34 * r + 0.56 * g + 0.10 * b, 0.0, 1.0)
        mono = _s_curve(mono, 0.42)
        # Subtle silver-gelatin toe & warm paper white
        mono = mono * 0.965 + 0.015
        out_r = mono * 1.005
        out_g = mono * 1.000
        out_b = mono * 0.990
        table = np.stack([out_r, out_g, out_b], axis=-1)

    elif lut_id == "film_cinestill_night":
        # Tungsten cool shadows + warm amber/crimson highlight bloom
        out_r = _s_curve(r, 0.24)
        out_g = _s_curve(g, 0.22)
        out_b = _s_curve(b, 0.20)
        sh_mask = 1.0 - _smoothstep(0.0, 0.55, luma)
        hi_mask = _smoothstep(0.55, 1.0, luma)
        # Cool teal shadows
        out_r = out_r - sh_mask * 0.045 + hi_mask * 0.055
        out_g = out_g + sh_mask * 0.010 + hi_mask * 0.015
        out_b = out_b + sh_mask * 0.065 - hi_mask * 0.040
        # Slight lifted cinema black floor
        out_r = out_r * 0.95 + 0.018
        out_g = out_g * 0.95 + 0.022
        out_b = out_b * 0.95 + 0.032
        table = np.stack([out_r, out_g, out_b], axis=-1)

    else:
        raise ValueError(f"Unknown built-in LUT: {lut_id!r}")

    clipped = np.clip(table, 0.0, 1.0).astype(np.float32, copy=False)
    flat = np.ascontiguousarray(clipped.reshape(-1, 3), dtype=np.float32)
    return ParsedCubeLut(
        size=_BUILTIN_LUT_SIZE,
        domain_min=np.zeros(3, dtype=np.float32),
        domain_max=np.ones(3, dtype=np.float32),
        table=clipped,
        flat_table=flat,
        title=_BUILTIN_META_BY_ID[lut_id].name,
    )


def _get_builtin_lut(lut_id: str) -> ParsedCubeLut:
    with _LUT_CACHE_LOCK:
        cached = _BUILTIN_LUT_CACHE.get(lut_id)
        if cached is not None:
            return cached
    built = _build_builtin_lut(lut_id)
    with _LUT_CACHE_LOCK:
        _BUILTIN_LUT_CACHE[lut_id] = built
    return built


def parse_cube_lut(cube_text: str) -> ParsedCubeLut:
    """Parse a standard Adobe `.cube` 3D LUT file into a validated (R, G, B, 3) float32 table."""
    if not isinstance(cube_text, str) or not cube_text.strip():
        raise ValueError("Empty .cube LUT content")

    title: str | None = None
    size: int | None = None
    domain_min = np.array([0.0, 0.0, 0.0], dtype=np.float32)
    domain_max = np.array([1.0, 1.0, 1.0], dtype=np.float32)
    rows: list[tuple[float, float, float]] = []

    for line_no, raw_line in enumerate(cube_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        upper = line.upper()
        if upper.startswith("TITLE"):
            rest = line[5:].strip()
            if len(rest) >= 2 and rest[0] == '"' and rest[-1] == '"':
                rest = rest[1:-1]
            title = rest.strip() or None
            continue
        if upper.startswith("LUT_1D_SIZE"):
            raise ValueError("1D .cube LUTs are not supported; please provide a 3D LUT (LUT_3D_SIZE)")
        if upper.startswith("LUT_3D_SIZE"):
            parts = line.split()
            if len(parts) != 2:
                raise ValueError(f"Malformed LUT_3D_SIZE on line {line_no}")
            try:
                size = int(parts[1])
            except ValueError as exc:
                raise ValueError(f"Invalid LUT_3D_SIZE integer on line {line_no}") from exc
            if size < 2 or size > _MAX_CUBE_SIZE:
                raise ValueError(f"LUT_3D_SIZE must be between 2 and {_MAX_CUBE_SIZE}, got {size}")
            continue
        if upper.startswith("DOMAIN_MIN"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Malformed DOMAIN_MIN on line {line_no}")
            try:
                vals = [float(parts[1]), float(parts[2]), float(parts[3])]
            except ValueError as exc:
                raise ValueError(f"Invalid DOMAIN_MIN floats on line {line_no}") from exc
            if not all(math.isfinite(v) for v in vals):
                raise ValueError(f"Non-finite DOMAIN_MIN on line {line_no}")
            domain_min = np.array(vals, dtype=np.float32)
            continue
        if upper.startswith("DOMAIN_MAX"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"Malformed DOMAIN_MAX on line {line_no}")
            try:
                vals = [float(parts[1]), float(parts[2]), float(parts[3])]
            except ValueError as exc:
                raise ValueError(f"Invalid DOMAIN_MAX floats on line {line_no}") from exc
            if not all(math.isfinite(v) for v in vals):
                raise ValueError(f"Non-finite DOMAIN_MAX on line {line_no}")
            domain_max = np.array(vals, dtype=np.float32)
            continue

        # Numeric RGB triple
        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"Malformed RGB entry on line {line_no}: expected 3 floats")
        try:
            r_v, g_v, b_v = float(parts[0]), float(parts[1]), float(parts[2])
        except ValueError as exc:
            raise ValueError(f"Invalid float in LUT data on line {line_no}") from exc
        if not (math.isfinite(r_v) and math.isfinite(g_v) and math.isfinite(b_v)):
            raise ValueError(f"Non-finite LUT value on line {line_no}")
        rows.append((r_v, g_v, b_v))

    if size is None:
        raise ValueError("Missing LUT_3D_SIZE header in .cube file")

    if np.any(domain_max <= domain_min):
        raise ValueError("DOMAIN_MAX must be strictly greater than DOMAIN_MIN on all channels")

    expected = size * size * size
    if len(rows) != expected:
        raise ValueError(
            f"Expected {expected} RGB entries for LUT_3D_SIZE {size}, found {len(rows)}"
        )

    # Adobe .cube ordering: R varies fastest, then G, then B -> shape (B, G, R, 3) -> transpose to (R, G, B, 3)
    arr_bgr = np.asarray(rows, dtype=np.float32).reshape((size, size, size, 3))
    table = np.ascontiguousarray(np.transpose(arr_bgr, (2, 1, 0, 3)), dtype=np.float32)
    flat = np.ascontiguousarray(table.reshape(-1, 3), dtype=np.float32)
    return ParsedCubeLut(
        size=size,
        domain_min=domain_min,
        domain_max=domain_max,
        table=table,
        flat_table=flat,
        title=title,
    )


def _sample_preview_swatches(lut: ParsedCubeLut) -> list[str]:
    """Generate 4 representative hex preview swatches by pushing reference tones through the LUT."""
    probe_rgb = np.array(
        [
            [[215, 165, 125], [120, 155, 185], [125, 145, 110], [45, 42, 48]],
        ],
        dtype=np.uint8,
    )
    mapped = _apply_parsed_lut(probe_rgb, lut, strength=1.0)
    swatches: list[str] = []
    for px in mapped[0]:
        swatches.append(f"#{int(px[0]):02X}{int(px[1]):02X}{int(px[2]):02X}")
    return swatches


def _luts_dir(data_dir: Path) -> Path:
    return Path(data_dir).expanduser().resolve() / "luts"


def _write_text_atomic(target_path: Path, text: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        target_path.parent
        / f".tmp.{target_path.name}.{os.getpid()}.{threading.get_ident()}"
    )
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def save_custom_lut(data_dir: Path, name: str, cube_text: str) -> LutInfoOut:
    """Validate and save a user-imported Adobe `.cube` 3D LUT into DATA_DIR/luts/."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("LUT name must not be empty")
    if len(clean_name) > 120:
        clean_name = clean_name[:120]

    parsed = parse_cube_lut(cube_text)
    slug = _SAFE_SLUG_RE.sub("_", clean_name.lower()).strip("_")[:48] or "look"
    lut_id = f"custom_{slug}"

    luts_root = _luts_dir(data_dir)
    luts_root.mkdir(parents=True, exist_ok=True)

    # Disambiguate collisions cleanly if an existing custom LUT has a different display name
    candidate_id = lut_id
    for idx in range(2, 100):
        cube_fp = luts_root / f"{candidate_id}.cube"
        meta_fp = luts_root / f"{candidate_id}.json"
        if not cube_fp.exists():
            break
        if meta_fp.is_file():
            try:
                existing_meta = json.loads(meta_fp.read_text(encoding="utf-8"))
                if str(existing_meta.get("name", "")).strip().lower() == clean_name.lower():
                    break
            except (OSError, json.JSONDecodeError):
                pass
        candidate_id = f"{lut_id}_{idx}"

    lut_id = candidate_id
    swatches = _sample_preview_swatches(parsed)
    info = LutInfoOut(
        id=lut_id,
        name=clean_name,
        description=(
            f"Custom {parsed.size}x{parsed.size}x{parsed.size} .cube 3D LUT"
            + (f" ({parsed.title})" if parsed.title and parsed.title != clean_name else "")
        ),
        category="custom",
        is_builtin=False,
        preview_swatches=swatches,
    )

    cube_path = (luts_root / f"{lut_id}.cube").resolve()
    meta_path = (luts_root / f"{lut_id}.json").resolve()
    if not cube_path.is_relative_to(luts_root) or not meta_path.is_relative_to(luts_root):
        raise ValueError("Invalid LUT target path")

    _write_text_atomic(cube_path, cube_text)
    _write_text_atomic(
        meta_path,
        json.dumps(info.model_dump(), indent=2, ensure_ascii=False),
    )

    # Invalidate custom cache entry for this path
    with _LUT_CACHE_LOCK:
        stale_keys = [k for k in _CUSTOM_LUT_CACHE if k[0] == str(cube_path)]
        for k in stale_keys:
            evicted = _CUSTOM_LUT_CACHE.pop(k, None)
            if evicted is not None:
                for pk in [pk for pk in _LUT_PIL_CACHE if pk[0] == id(evicted)]:
                    _LUT_PIL_CACHE.pop(pk, None)

    return info


def list_available_luts(data_dir: Path | None = None) -> list[LutInfoOut]:
    """Return built-in film looks followed by any valid custom `.cube` LUTs in DATA_DIR/luts/."""
    items: list[LutInfoOut] = list(_BUILTIN_META)
    if data_dir is None:
        return items

    luts_root = _luts_dir(data_dir)
    if not luts_root.is_dir():
        return items

    for cube_path in sorted(luts_root.glob("*.cube")):
        lut_id = cube_path.stem
        if not _SAFE_LUT_ID_RE.match(lut_id) or lut_id in _BUILTIN_META_BY_ID:
            continue
        meta_path = luts_root / f"{lut_id}.json"
        if meta_path.is_file():
            try:
                raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                items.append(LutInfoOut.model_validate(raw_meta))
                continue
            except Exception as exc:
                logger.debug("Falling back to .cube parse for %s metadata: %s", cube_path.name, exc)

        try:
            parsed = parse_cube_lut(cube_path.read_text(encoding="utf-8"))
            items.append(
                LutInfoOut(
                    id=lut_id,
                    name=parsed.title or lut_id.replace("_", " ").title(),
                    description=f"Custom {parsed.size}x{parsed.size}x{parsed.size} .cube 3D LUT",
                    category="custom",
                    is_builtin=False,
                    preview_swatches=_sample_preview_swatches(parsed),
                )
            )
        except Exception as exc:
            logger.warning("Skipping invalid custom LUT %s: %s", cube_path.name, exc)

    return items


def _load_lut(lut_id: str, data_dir: Path | None) -> ParsedCubeLut:
    if lut_id in _BUILTIN_META_BY_ID:
        return _get_builtin_lut(lut_id)

    if not _SAFE_LUT_ID_RE.match(lut_id):
        raise ValueError(f"Invalid LUT id: {lut_id!r}")
    if data_dir is None:
        raise ValueError(f"Unknown built-in LUT {lut_id!r} and no data_dir provided for custom LUTs")

    luts_root = _luts_dir(data_dir)
    cube_path = (luts_root / f"{lut_id}.cube").resolve()
    if not cube_path.is_relative_to(luts_root) or not cube_path.is_file():
        raise ValueError(f"LUT {lut_id!r} not found")

    mtime_ns = int(cube_path.stat().st_mtime_ns)
    cache_key = (str(cube_path), mtime_ns)
    with _LUT_CACHE_LOCK:
        cached = _CUSTOM_LUT_CACHE.get(cache_key)
        if cached is not None:
            return cached

    parsed = parse_cube_lut(cube_path.read_text(encoding="utf-8"))
    with _LUT_CACHE_LOCK:
        # Keep cache bounded
        if len(_CUSTOM_LUT_CACHE) >= 32:
            _CUSTOM_LUT_CACHE.clear()
        _CUSTOM_LUT_CACHE[cache_key] = parsed
    return parsed


_LUT_STRIP_TARGET_PIXELS = 1_500_000
_LUT_PARALLEL_MIN_PIXELS = 1_000_000
_LUT_PIL_CACHE: dict[tuple[int, int], tuple[ParsedCubeLut, ImageFilter.Color3DLUT]] = {}


def _can_use_pil_color3dlut(lut: ParsedCubeLut) -> bool:
    if not (2 <= lut.size <= _MAX_CUBE_SIZE):
        return False
    if not (
        np.allclose(lut.domain_min, 0.0, atol=1e-6)
        and np.allclose(lut.domain_max, 1.0, atol=1e-6)
    ):
        return False
    t_min = float(np.min(lut.table))
    t_max = float(np.max(lut.table))
    return t_min >= -1e-6 and t_max <= 1.0 + 1e-6


def _get_pil_color3dlut(lut: ParsedCubeLut, strength: float) -> ImageFilter.Color3DLUT:
    """Build (and cache) a Pillow C Color3DLUT pre-blended with identity for exact strength."""
    s_q = int(round(strength * 10_000))
    cache_key = (id(lut), s_q)
    with _LUT_CACHE_LOCK:
        cached = _LUT_PIL_CACHE.get(cache_key)
        if cached is not None and cached[0] is lut:
            return cached[1]

    s = float(max(0.0, min(1.0, strength)))
    if s < 1.0:
        ident = _make_identity_grid(lut.size)
        blended = np.clip(ident + (lut.table - ident) * np.float32(s), 0.0, 1.0)
    else:
        blended = np.clip(lut.table, 0.0, 1.0)

    # Pillow Color3DLUT expects R varying fastest, then G, then B -> transpose (R,G,B,3) to (B,G,R,3)
    pil_table = np.ascontiguousarray(np.transpose(blended, (2, 1, 0, 3)), dtype=np.float32).reshape(-1)
    pil_lut = ImageFilter.Color3DLUT(lut.size, pil_table, channels=3)

    with _LUT_CACHE_LOCK:
        if len(_LUT_PIL_CACHE) >= 64:
            _LUT_PIL_CACHE.clear()
        _LUT_PIL_CACHE[cache_key] = (lut, pil_lut)
    return pil_lut


def _apply_parsed_lut_float_strip_inplace(
    work: np.ndarray,
    lut: ParsedCubeLut,
    strength: float,
) -> np.ndarray:
    """In-place cache-friendly vectorized trilinear 3D LUT on a contiguous (H, W, 3) float32 strip."""
    pixels = work.reshape(-1, 3)
    n = lut.size
    n2 = n * n
    ft = lut.flat_table

    dmin = lut.domain_min
    dmax = lut.domain_max
    is_unit = (
        float(dmin[0]) == 0.0
        and float(dmin[1]) == 0.0
        and float(dmin[2]) == 0.0
        and float(dmax[0]) == 1.0
        and float(dmax[1]) == 1.0
        and float(dmax[2]) == 1.0
    )
    if is_unit:
        coords = np.clip(pixels, np.float32(0.0), np.float32(1.0))
        coords *= np.float32(n - 1)
    else:
        scale_inv = np.float32(1.0) / np.maximum(dmax - dmin, np.float32(1e-6))
        coords = np.subtract(pixels, dmin)
        coords *= scale_inv
        np.clip(coords, np.float32(0.0), np.float32(1.0), out=coords)
        coords *= np.float32(n - 1)

    r0 = coords[:, 0].astype(np.int32)
    g0 = coords[:, 1].astype(np.int32)
    b0 = coords[:, 2].astype(np.int32)

    fr = (coords[:, 0] - r0)[:, None]
    fg = (coords[:, 1] - g0)[:, None]
    fb = (coords[:, 2] - b0)[:, None]

    dr = (r0 < (n - 1)).astype(np.int32) * n2
    dg = (g0 < (n - 1)).astype(np.int32) * n
    db = (b0 < (n - 1)).astype(np.int32)

    idx = r0 * n2 + g0 * n + b0

    c00 = ft[idx]
    tmp = ft[idx + db]
    tmp -= c00
    tmp *= fb
    c00 += tmp

    idx_g = idx + dg
    c01 = ft[idx_g]
    tmp = ft[idx_g + db]
    tmp -= c01
    tmp *= fb
    c01 += tmp

    c01 -= c00
    c01 *= fg
    c00 += c01

    idx_r = idx + dr
    c10 = ft[idx_r]
    tmp = ft[idx_r + db]
    tmp -= c10
    tmp *= fb
    c10 += tmp

    idx_rg = idx_r + dg
    c11 = ft[idx_rg]
    tmp = ft[idx_rg + db]
    tmp -= c11
    tmp *= fb
    c11 += tmp

    c11 -= c10
    c11 *= fg
    c10 += c11

    c10 -= c00
    c10 *= fr
    c00 += c10

    s = float(max(0.0, min(1.0, strength)))
    if s < 1.0:
        c00 -= pixels
        c00 *= np.float32(s)
        pixels += c00
    else:
        np.copyto(pixels, c00)
    np.clip(pixels, np.float32(0.0), np.float32(1.0), out=pixels)
    return work


def _apply_parsed_lut(
    rgb_array: np.ndarray,
    lut: ParsedCubeLut,
    strength: float,
    *,
    inplace_u8: bool = False,
) -> np.ndarray:
    """Fast strip-chunked trilinear 3D LUT on (H, W, 3) uint8 or float32 RGB arrays."""
    h, w = int(rgb_array.shape[0]), int(rgb_array.shape[1])
    total_px = h * w
    is_uint8 = rgb_array.dtype == np.uint8

    if is_uint8 and _can_use_pil_color3dlut(lut):
        pil_lut = _get_pil_color3dlut(lut, strength)
        out_u8 = rgb_array if (inplace_u8 and rgb_array.flags.c_contiguous) else np.empty((h, w, 3), dtype=np.uint8)
        if total_px < _LUT_PARALLEL_MIN_PIXELS:
            src_c = np.ascontiguousarray(rgb_array)
            res = np.asarray(Image.fromarray(src_c, mode="RGB").filter(pil_lut), dtype=np.uint8)
            if out_u8 is rgb_array:
                np.copyto(out_u8, res)
                return out_u8
            return np.ascontiguousarray(res)

        strip_rows = max(64, min(512, _LUT_STRIP_TARGET_PIXELS // max(w, 1)))
        slices = [(y, min(y + strip_rows, h)) for y in range(0, h, strip_rows)]
        workers = min(8, os.cpu_count() or 1, len(slices))

        def _pil_strip(y0: int, y1: int) -> None:
            src_strip = np.ascontiguousarray(rgb_array[y0:y1])
            mapped_im = Image.fromarray(src_strip, mode="RGB").filter(pil_lut)
            out_u8[y0:y1] = np.asarray(mapped_im, dtype=np.uint8)

        if workers <= 1:
            for y0, y1 in slices:
                _pil_strip(y0, y1)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_pil_strip, y0, y1) for y0, y1 in slices]
                for fut in futs:
                    fut.result()
        return out_u8

    strip_rows = max(32, min(256, (_LUT_STRIP_TARGET_PIXELS // 2) // max(w, 1)))
    slices = [(y, min(y + strip_rows, h)) for y in range(0, h, strip_rows)]

    if is_uint8:
        out_u8 = rgb_array if (inplace_u8 and rgb_array.flags.c_contiguous) else np.empty((h, w, 3), dtype=np.uint8)

        def _u8_strip(y0: int, y1: int) -> None:
            work_f = np.empty((y1 - y0, w, 3), dtype=np.float32)
            np.multiply(rgb_array[y0:y1], np.float32(1.0 / 255.0), out=work_f, casting="unsafe")
            _apply_parsed_lut_float_strip_inplace(work_f, lut, strength)
            work_f *= np.float32(255.0)
            np.rint(work_f, out=work_f)
            np.clip(work_f, np.float32(0.0), np.float32(255.0), out=work_f)
            np.copyto(out_u8[y0:y1], work_f, casting="unsafe")

        workers = min(4, os.cpu_count() or 1, len(slices)) if total_px >= _LUT_PARALLEL_MIN_PIXELS else 1
        if workers <= 1:
            for y0, y1 in slices:
                _u8_strip(y0, y1)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_u8_strip, y0, y1) for y0, y1 in slices]
                for fut in futs:
                    fut.result()
        return out_u8

    out_f = np.empty((h, w, 3), dtype=np.float32)

    def _f32_strip(y0: int, y1: int) -> None:
        strip_f = np.ascontiguousarray(rgb_array[y0:y1], dtype=np.float32).copy()
        _apply_parsed_lut_float_strip_inplace(strip_f, lut, strength)
        out_f[y0:y1] = strip_f

    workers = min(4, os.cpu_count() or 1, len(slices)) if total_px >= _LUT_PARALLEL_MIN_PIXELS else 1
    if workers <= 1:
        for y0, y1 in slices:
            _f32_strip(y0, y1)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_f32_strip, y0, y1) for y0, y1 in slices]
            for fut in futs:
                fut.result()
    return out_f


def apply_lut_to_rgb(
    rgb_array: np.ndarray,
    lut_id: str | None,
    strength: float = 1.0,
    data_dir: Path | None = None,
    *,
    inplace_u8: bool = False,
) -> np.ndarray:
    """Apply a built-in or custom `.cube` 3D LUT to an (H, W, 3) RGB numpy array."""
    if not lut_id or strength <= 0.0:
        return rgb_array if inplace_u8 else rgb_array.copy()
    if rgb_array.ndim != 3 or rgb_array.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) RGB array, got shape {rgb_array.shape}")
    lut = _load_lut(str(lut_id).strip(), data_dir)
    return _apply_parsed_lut(rgb_array, lut, float(strength), inplace_u8=inplace_u8)
