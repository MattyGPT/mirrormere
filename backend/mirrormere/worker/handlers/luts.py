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

_BUILTIN_LUT_SIZE = 32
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


@dataclass(frozen=True, slots=True)
class _OkLabFilmProfile:
    """OKLab D65 procedural film profile with 9-knot Hermite tone curve, hue sectors & skin guard."""

    knots: tuple[float, float, float, float, float, float, float, float, float]
    shade: tuple[float, float] = (0.0, 0.0)  # thousandths of OKLab (a, b)
    sun: tuple[float, float] = (0.0, 0.0)
    foliage: tuple[float, float] = (0.0, 1.0)  # (hue degrees, chroma gain)
    sky: tuple[float, float] = (0.0, 1.0)
    warm: tuple[float, float] = (0.0, 1.0)
    sky_depth: float = 0.0
    mono: bool = False


_BUILTIN_PROFILES: dict[str, _OkLabFilmProfile] = {
    "film_portra_subtle": _OkLabFilmProfile(
        knots=(0.068, 0.145, 0.248, 0.378, 0.522, 0.662, 0.790, 0.896, 0.992),
        shade=(4.0, -6.0),
        sun=(7.0, 18.0),
        foliage=(-7.0, 0.90),
        sky=(-6.0, 0.92),
        warm=(3.0, 1.04),
    ),
    "film_classic_chrome": _OkLabFilmProfile(
        knots=(0.042, 0.102, 0.201, 0.339, 0.498, 0.660, 0.801, 0.904, 0.997),
        shade=(-3.0, -8.0),
        sun=(4.0, 6.0),
        foliage=(6.0, 1.04),
        sky=(4.0, 1.20),
        warm=(-4.0, 1.19),
        sky_depth=0.041,
    ),
    "film_trix_bw": _OkLabFilmProfile(
        knots=(0.072, 0.118, 0.196, 0.325, 0.492, 0.672, 0.820, 0.922, 0.996),
        mono=True,
    ),
    "film_cinestill_night": _OkLabFilmProfile(
        knots=(0.075, 0.117, 0.219, 0.349, 0.493, 0.638, 0.769, 0.879, 0.983),
        shade=(-22.0, -18.0),
        sun=(13.0, 19.0),
        foliage=(15.0, 0.70),
        sky=(-17.0, 0.92),
        warm=(3.0, 1.07),
    ),
    "film_studio_natural": _OkLabFilmProfile(
        knots=(0.025, 0.121, 0.245, 0.385, 0.526, 0.658, 0.780, 0.893, 0.998),
        shade=(-1.0, -3.0),
        sun=(2.0, 3.0),
        foliage=(3.0, 0.94),
        sky=(-2.0, 1.02),
    ),
    "film_gold_400": _OkLabFilmProfile(
        knots=(0.115, 0.157, 0.239, 0.369, 0.518, 0.666, 0.796, 0.897, 0.991),
        shade=(6.0, -10.0),
        sun=(10.0, 25.0),
        foliage=(-11.0, 0.86),
        sky=(-10.0, 0.86),
        warm=(4.0, 1.09),
    ),
    "film_nord_100": _OkLabFilmProfile(
        knots=(0.102, 0.153, 0.254, 0.383, 0.522, 0.654, 0.776, 0.886, 0.993),
        shade=(-13.0, -15.0),
        sun=(-4.0, -6.0),
        foliage=(14.0, 0.68),
        sky=(-9.0, 0.94),
        warm=(-3.0, 0.86),
    ),
    "film_fade_200": _OkLabFilmProfile(
        knots=(0.198, 0.224, 0.294, 0.408, 0.541, 0.664, 0.771, 0.866, 0.967),
        shade=(11.0, -9.0),
        sun=(7.0, 15.0),
        foliage=(-7.0, 0.67),
        sky=(-4.0, 0.72),
        warm=(0.0, 0.84),
    ),
}


_BUILTIN_META: tuple[LutInfoOut, ...] = (
    LutInfoOut(
        id="film_portra_subtle",
        name="Warm Portra",
        description="OKLab golden highlights, skin-protected warmth, and gently lifted matte blacks.",
        category="color_negative",
        is_builtin=True,
        preview_swatches=["#D8A47F", "#E8C59E", "#7B8C7A", "#3A2F2B"],
    ),
    LutInfoOut(
        id="film_classic_chrome",
        name="Classic Chrome",
        description="Rich slide-film contrast, deepened cerulean skies, and crisp editorial separation.",
        category="documentary",
        is_builtin=True,
        preview_swatches=["#4B738F", "#B67D56", "#6D8362", "#1E242B"],
    ),
    LutInfoOut(
        id="film_trix_bw",
        name="Crisp Tri-X B&W",
        description="Yellow-filter panchromatic OKLab monochrome with glowing skin and dramatic skies.",
        category="monochrome",
        is_builtin=True,
        preview_swatches=["#18181A", "#525256", "#A4A4A8", "#ECECE8"],
    ),
    LutInfoOut(
        id="film_cinestill_night",
        name="Cine 800 Night",
        description="Cool teal shadows with warm tungsten highlights and skin-safe evening separation.",
        category="tungsten",
        is_builtin=True,
        preview_swatches=["#1E3A4C", "#365B6D", "#D97A4A", "#F2C185"],
    ),
    LutInfoOut(
        id="film_studio_natural",
        name="Studio Natural",
        description="Clean OKLab neutral tone polish with subtle contrast and true-to-life skin tones.",
        category="natural",
        is_builtin=True,
        preview_swatches=["#D8B296", "#88A8C4", "#7C9272", "#282A30"],
    ),
    LutInfoOut(
        id="film_gold_400",
        name="Gold 400",
        description="Sun-drenched consumer negative with warm amber highlights and mellowed greens.",
        category="color_negative",
        is_builtin=True,
        preview_swatches=["#E4AD72", "#F2CE96", "#848F68", "#3B312B"],
    ),
    LutInfoOut(
        id="film_nord_100",
        name="Nord 100",
        description="Crisp cool Scandinavian clarity with restrained emerald foliage and clean shadows.",
        category="cool",
        is_builtin=True,
        preview_swatches=["#7998AA", "#C7D2D9", "#5C756A", "#232D36"],
    ),
    LutInfoOut(
        id="film_fade_200",
        name="Fade 200",
        description="Lifted matte shadow floor and gentle vintage pastel color restraint.",
        category="vintage",
        is_builtin=True,
        preview_swatches=["#D4B59E", "#A6B0B8", "#8B9382", "#474143"],
    ),
)

_BUILTIN_META_BY_ID: dict[str, LutInfoOut] = {item.id: item for item in _BUILTIN_META}

_LUT_CACHE_LOCK = threading.Lock()
_BUILTIN_LUT_CACHE: dict[str, ParsedCubeLut] = {}
_CUSTOM_LUT_CACHE: dict[tuple[str, int], ParsedCubeLut] = {}
_EPHEMERAL_LUT_CACHE: dict[str, ParsedCubeLut] = {}


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / max(edge1 - edge0, 1e-6), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _srgb_to_linear(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, np.power(np.maximum(x + 0.055, 0.0) / 1.055, 2.4))


def _linear_to_srgb(x: np.ndarray) -> np.ndarray:
    c = np.clip(x, 0.0, 1.0)
    return np.where(c <= 0.0031308, 12.92 * c, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)


def _hermite_curve_9(x_in: np.ndarray, knots: tuple[float, ...]) -> np.ndarray:
    """Evaluate a C1 Hermite spline over 9 evenly spaced knots in [0, 1]."""
    k = np.asarray(knots, dtype=np.float64)
    x = np.clip(x_in, 0.0, 1.0) * 8.0
    idx = np.minimum(np.floor(x).astype(np.int32), 7)
    f = x - idx
    v0 = k[idx]
    v1 = k[idx + 1]
    prev_k = k[np.maximum(idx - 1, 0)]
    next_k = k[np.minimum(idx + 2, 8)]
    start = np.where(idx == 0, v1 - v0, (v1 - prev_k) * 0.5)
    end = np.where(idx == 7, v1 - v0, (next_k - v0) * 0.5)
    return v0 + (v1 - v0) * f * f * (3.0 - 2.0 * f) + f * (1.0 - f) * (start * (1.0 - f) - end * f)


def _oklab_sector(angle_deg: np.ndarray, center: float, radius: float) -> np.ndarray:
    d = np.abs(angle_deg - center)
    dist = np.minimum(d, 360.0 - d)
    return 1.0 - _smoothstep(radius * 0.18, radius, dist)


def _oklab_to_srgb_gamut_projected(
    light: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
) -> np.ndarray:
    """Convert OKLab (L, a, b) to sRGB with constant-lightness hue-preserving gamut projection."""

    def _convert(scale: np.ndarray | float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        l_c = light + scale * (0.3963377774 * a + 0.2158037573 * b)
        m_c = light - scale * (0.1055613458 * a + 0.0638541728 * b)
        s_c = light - scale * (0.0894841775 * a + 1.291485548 * b)
        l3 = l_c * l_c * l_c
        m3 = m_c * m_c * m_c
        s3 = s_c * s_c * s_c
        red = 4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
        green = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
        blue = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.707614701 * s3
        return red, green, blue

    def _in_gamut(r: np.ndarray, g: np.ndarray, bl: np.ndarray) -> np.ndarray:
        mn = np.minimum(np.minimum(r, g), bl)
        mx = np.maximum(np.maximum(r, g), bl)
        return (mn >= -1e-6) & (mx <= 1.0 + 1e-6)

    red, green, blue = _convert(1.0)
    oob = ~_in_gamut(red, green, blue)
    if np.any(oob):
        lo = np.zeros_like(light)
        hi = np.ones_like(light)
        # 9 iterations of binary search -> < 0.002 chroma error along exact OKLab hue
        for _ in range(9):
            mid = (lo + hi) * 0.5
            mr, mg, mb = _convert(mid)
            inside = _in_gamut(mr, mg, mb)
            lo = np.where(inside, mid, lo)
            hi = np.where(inside, hi, mid)
        pr, pg, pb = _convert(lo)
        red = np.where(oob, pr, red)
        green = np.where(oob, pg, green)
        blue = np.where(oob, pb, blue)

    return np.stack([_linear_to_srgb(red), _linear_to_srgb(green), _linear_to_srgb(blue)], axis=-1)


def _oklab_grade_grid(grid: np.ndarray, profile: _OkLabFilmProfile) -> np.ndarray:
    """Grade an sRGB [0, 1] grid in OKLab D65 with skin-tone guard and gamut projection."""
    lin = _srgb_to_linear(grid.astype(np.float64, copy=False))
    r = lin[..., 0]
    g = lin[..., 1]
    b = lin[..., 2]

    l_c = np.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m_c = np.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s_c = np.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)

    light = 0.2104542553 * l_c + 0.793617785 * m_c - 0.0040720468 * s_c
    a_ok = 1.9779984951 * l_c - 2.428592205 * m_c + 0.4505937099 * s_c
    b_ok = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.808675766 * s_c

    if profile.mono:
        # Yellow-lens monochrome response: brightens skin/oranges and deepens blue skies.
        v = _hermite_curve_9(light + 0.18 * b_ok + 0.045 * a_ok, profile.knots)
        gray = _linear_to_srgb(v * v * v)
        return np.stack([gray, gray, gray], axis=-1)

    chroma = np.hypot(a_ok, b_ok)
    angle = np.degrees(np.arctan2(b_ok, a_ok))

    # Analytical skin-tone protection mask across wide luminance range (no face detection required).
    skin = (
        _oklab_sector(angle, 50.0, 41.0)
        * _smoothstep(0.018, 0.055, chroma)
        * (1.0 - _smoothstep(0.14, 0.22, chroma))
        * _smoothstep(0.15, 0.34, light)
        * (1.0 - _smoothstep(0.86, 0.99, light))
    )
    green = _oklab_sector(angle, 135.0, 63.0)
    blue = _oklab_sector(angle, -115.0, 75.0)
    orange = _oklab_sector(angle, 41.0, 63.0)
    guard = 1.0 - 0.84 * skin

    rotation = np.radians(
        (green * profile.foliage[0] + blue * profile.sky[0] + orange * profile.warm[0]) * guard
    )
    gain = (
        green * (profile.foliage[1] - 1.0)
        + blue * (profile.sky[1] - 1.0)
        + orange * (profile.warm[1] - 1.0)
    )
    saturation = 1.0 + gain * guard * (1.0 - 0.7 * _smoothstep(0.16, 0.29, chroma))
    cos_r = np.cos(rotation) * saturation
    sin_r = np.sin(rotation) * saturation

    target_l = _hermite_curve_9(light, profile.knots) - blue * _smoothstep(0.025, 0.14, chroma) * profile.sky_depth
    weight = (
        _smoothstep(0.05, 0.29, light)
        * (1.0 - _smoothstep(0.77, 1.0, light))
        * (1.0 - 0.55 * _smoothstep(0.08, 0.23, chroma))
        * guard
        * 0.001
    )
    hi = _smoothstep(0.28, 0.72, light)
    aa = a_ok * cos_r - b_ok * sin_r + weight * (profile.shade[0] + (profile.sun[0] - profile.shade[0]) * hi)
    bb = b_ok * cos_r + a_ok * sin_r + weight * (profile.shade[1] + (profile.sun[1] - profile.shade[1]) * hi)
    return _oklab_to_srgb_gamut_projected(target_l, aa, bb)


def _make_identity_grid(size: int = _BUILTIN_LUT_SIZE) -> np.ndarray:
    axis = np.linspace(0.0, 1.0, size, dtype=np.float32)
    rr, gg, bb = np.meshgrid(axis, axis, axis, indexing="ij")
    return np.stack([rr, gg, bb], axis=-1).astype(np.float32, copy=False)


def _build_builtin_lut(lut_id: str) -> ParsedCubeLut:
    profile = _BUILTIN_PROFILES.get(lut_id)
    if profile is None:
        raise ValueError(f"Unknown built-in LUT: {lut_id!r}")

    grid = _make_identity_grid(_BUILTIN_LUT_SIZE)
    table = _oklab_grade_grid(grid, profile)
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

    with _LUT_CACHE_LOCK:
        ephemeral = _EPHEMERAL_LUT_CACHE.get(lut_id)
        if ephemeral is not None:
            return ephemeral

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


def serialize_cube_lut(lut: ParsedCubeLut, title: str | None = None) -> str:
    """Serialize a ParsedCubeLut into standard Adobe `.cube` text (R varies fastest, then G, then B)."""
    safe_title = (title or lut.title or "Mirrormere Look").replace('"', "'").strip() or "Mirrormere Look"
    # table is (R, G, B, 3) -> transpose to (B, G, R, 3) so R varies fastest
    bgr = np.clip(np.transpose(lut.table, (2, 1, 0, 3)), 0.0, 1.0).reshape(-1, 3)
    lines = [
        f'TITLE "{safe_title}"',
        f"LUT_3D_SIZE {int(lut.size)}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    lines.extend(f"{row[0]:.6f} {row[1]:.6f} {row[2]:.6f}" for row in bgr)
    return "\n".join(lines) + "\n"


def export_lut_texture_rgb8(
    lut_id: str,
    data_dir: Path | None = None,
    *,
    size: int = _BUILTIN_LUT_SIZE,
) -> bytes:
    """Export any built-in or custom 3D LUT as exact `size^3 * 3` raw RGB uint8 bytes for WebGL2 sampler3D.

    For `size=32`, returns exactly `32 * 32 * 32 * 3 = 98,304` bytes ordered `(B, G, R, 3)`
    where R varies fastest (X), G next (Y), and B slowest (Z) matching `gl.texImage3D`.
    """
    target_size = int(size)
    if target_size < 2 or target_size > _MAX_CUBE_SIZE:
        raise ValueError(f"Unsupported LUT texture size: {target_size}")

    lut = _load_lut(str(lut_id).strip(), data_dir)
    if (
        lut.size == target_size
        and np.allclose(lut.domain_min, 0.0, atol=1e-6)
        and np.allclose(lut.domain_max, 1.0, atol=1e-6)
    ):
        table = lut.table
    else:
        grid = _make_identity_grid(target_size)
        # Reshape (N, N, N, 3) -> (N*N, N, 3) and resample in float32 trilinear
        resampled = _apply_parsed_lut(grid.reshape(target_size * target_size, target_size, 3), lut, strength=1.0)
        table = resampled.reshape(target_size, target_size, target_size, 3)

    # WebGL2 3D texture memory layout: X=R fastest, Y=G middle, Z=B slowest -> (B, G, R, 3)
    bgr = np.ascontiguousarray(np.transpose(np.clip(table, 0.0, 1.0), (2, 1, 0, 3)), dtype=np.float32)
    u8 = np.clip(np.rint(bgr * np.float32(255.0)), 0.0, 255.0).astype(np.uint8)
    return u8.tobytes()


def _rgb_to_oklab_flat(rgb: np.ndarray, *, max_samples: int = 4096) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Subsample an RGB image cleanly and convert to OKLab `(L, a, b)` 1D float64 vectors (<1 ms)."""
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected (H, W, 3) RGB array, got shape {arr.shape}")
    h, w = arr.shape[:2]
    total = h * w
    if total > max_samples:
        step = max(1, int(math.sqrt(total / float(max_samples))))
        sampled = arr[::step, ::step, :3]
    else:
        sampled = arr[:, :, :3]

    if sampled.dtype == np.uint8:
        srgb = sampled.astype(np.float64) * (1.0 / 255.0)
    else:
        srgb = np.clip(sampled.astype(np.float64), 0.0, 1.0)

    lin = _srgb_to_linear(srgb)
    r, g, b = lin[..., 0].reshape(-1), lin[..., 1].reshape(-1), lin[..., 2].reshape(-1)
    l_c = np.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m_c = np.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s_c = np.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)

    light = 0.2104542553 * l_c + 0.793617785 * m_c - 0.0040720468 * s_c
    a_ok = 1.9779984951 * l_c - 2.428592205 * m_c + 0.4505937099 * s_c
    b_ok = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.808675766 * s_c
    return light, a_ok, b_ok


def build_reference_match_lut(
    source_rgb: np.ndarray,
    reference_rgb: np.ndarray,
    *,
    name: str = "Matched Look",
    data_dir: Path | None = None,
    size: int = _BUILTIN_LUT_SIZE,
) -> LutInfoOut:
    """Compute a <10 ms local OKLab quantile tone-curve + hue-sector chroma transfer 32^3 `.cube` LUT.

    When `data_dir` is provided, persists the `.cube` LUT into `DATA_DIR/luts/` via `save_custom_lut`.
    When `data_dir` is None, caches the LUT in-memory so `apply_lut_to_rgb` & `export_lut_texture_rgb8`
    can immediately consume the returned `LutInfoOut.id`.
    """
    src_l, src_a, src_b = _rgb_to_oklab_flat(source_rgb)
    ref_l, ref_a, ref_b = _rgb_to_oklab_flat(reference_rgb)

    # 1. Monotone OKLab quantile lightness transfer anchored smoothly at [0, 1]
    quantiles = np.array([0.02, 0.12, 0.25, 0.40, 0.50, 0.65, 0.80, 0.90, 0.98], dtype=np.float64)
    src_q = np.quantile(src_l, quantiles)
    ref_q = np.quantile(ref_l, quantiles)

    # Damp extreme lightness shifts slightly so tone transfer stays photographic & non-inverting
    blended_ref_q = src_q + (ref_q - src_q) * 0.82
    xs = np.concatenate([[0.0], np.clip(src_q, 0.005, 0.995), [1.0]])
    ys = np.concatenate([[0.0], np.clip(blended_ref_q, 0.005, 0.995), [1.0]])
    # Enforce strict monotonicity on xs and non-decreasing ys
    for i in range(1, len(xs)):
        if xs[i] <= xs[i - 1] + 1e-4:
            xs[i] = min(1.0, xs[i - 1] + 1e-4)
        if ys[i] < ys[i - 1]:
            ys[i] = ys[i - 1]
    xs[-1] = 1.0
    ys[-1] = max(ys[-2], 1.0)

    # 2. Shadow / Highlight OKLab (a, b) color-cast transfer (split-tone transfer)
    src_sh = src_l <= float(np.quantile(src_l, 0.35))
    src_hi = src_l >= float(np.quantile(src_l, 0.65))
    ref_sh = ref_l <= float(np.quantile(ref_l, 0.35))
    ref_hi = ref_l >= float(np.quantile(ref_l, 0.65))

    d_sh_a = float(np.clip(np.median(ref_a[ref_sh]) - np.median(src_a[src_sh]), -0.06, 0.06)) if (np.any(src_sh) and np.any(ref_sh)) else 0.0
    d_sh_b = float(np.clip(np.median(ref_b[ref_sh]) - np.median(src_b[src_sh]), -0.06, 0.06)) if (np.any(src_sh) and np.any(ref_sh)) else 0.0
    d_hi_a = float(np.clip(np.median(ref_a[ref_hi]) - np.median(src_a[src_hi]), -0.06, 0.06)) if (np.any(src_hi) and np.any(ref_hi)) else 0.0
    d_hi_b = float(np.clip(np.median(ref_b[ref_hi]) - np.median(src_b[src_hi]), -0.06, 0.06)) if (np.any(src_hi) and np.any(ref_hi)) else 0.0

    # 3. 6-sector OKLab hue-sector chroma ratio & subtle hue attraction
    src_c = np.hypot(src_a, src_b)
    ref_c = np.hypot(ref_a, ref_b)
    src_ang = np.degrees(np.arctan2(src_b, src_a))
    ref_ang = np.degrees(np.arctan2(ref_b, ref_a))

    global_src_c = max(0.015, float(np.mean(src_c)))
    global_ref_c = float(np.mean(ref_c))
    global_chroma_ratio = float(np.clip(global_ref_c / global_src_c, 0.25, 1.85))
    is_mono_ref = global_ref_c < 0.008

    sector_centers = (-150.0, -90.0, -30.0, 30.0, 90.0, 150.0)
    sector_chroma_gains: list[float] = []
    sector_hue_shifts: list[float] = []
    for center in sector_centers:
        sw = _oklab_sector(src_ang, center, 48.0) * _smoothstep(0.015, 0.05, src_c)
        rw = _oklab_sector(ref_ang, center, 48.0) * _smoothstep(0.015, 0.05, ref_c)
        sw_sum = float(sw.sum())
        rw_sum = float(rw.sum())
        if sw_sum >= 12.0 and rw_sum >= 12.0:
            sc_mean = float((src_c * sw).sum() / sw_sum)
            rc_mean = float((ref_c * rw).sum() / rw_sum)
            ratio = float(np.clip(rc_mean / max(sc_mean, 0.012), 0.4, 1.8))
            # Shrink gently toward global ratio based on support
            conf = min(1.0, min(sw_sum, rw_sum) / 80.0)
            sector_chroma_gains.append(global_chroma_ratio * (1.0 - conf) + ratio * conf)

            # Circular mean hue offset in this sector (clamped to +/- 14 deg to stay natural)
            s_rad = np.radians(src_ang)
            r_rad = np.radians(ref_ang)
            s_mean_ang = math.degrees(math.atan2(float((np.sin(s_rad) * sw).sum()), float((np.cos(s_rad) * sw).sum())))
            r_mean_ang = math.degrees(math.atan2(float((np.sin(r_rad) * rw).sum()), float((np.cos(r_rad) * rw).sum())))
            dh = ((r_mean_ang - s_mean_ang + 180.0) % 360.0) - 180.0
            sector_hue_shifts.append(float(np.clip(dh * 0.55 * conf, -14.0, 14.0)))
        else:
            sector_chroma_gains.append(global_chroma_ratio)
            sector_hue_shifts.append(0.0)

    # 4. Evaluate transfer across the 32^3 sRGB identity lattice in vectorized NumPy
    grid = _make_identity_grid(int(size))
    lin = _srgb_to_linear(grid.astype(np.float64, copy=False))
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l_c = np.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m_c = np.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s_c = np.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)

    gl = 0.2104542553 * l_c + 0.793617785 * m_c - 0.0040720468 * s_c
    ga = 1.9779984951 * l_c - 2.428592205 * m_c + 0.4505937099 * s_c
    gb = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.808675766 * s_c

    target_l = np.interp(np.clip(gl, 0.0, 1.0), xs, ys)

    if is_mono_ref:
        aa = np.zeros_like(ga)
        bb = np.zeros_like(gb)
    else:
        g_chroma = np.hypot(ga, gb)
        g_ang = np.degrees(np.arctan2(gb, ga))
        w_sum = np.full_like(gl, 1e-6)
        c_gain = np.zeros_like(gl)
        h_shift = np.zeros_like(gl)
        for center, cg, hs in zip(sector_centers, sector_chroma_gains, sector_hue_shifts, strict=True):
            sec_w = _oklab_sector(g_ang, center, 60.0)
            w_sum += sec_w
            c_gain += sec_w * cg
            h_shift += sec_w * hs
        c_gain /= w_sum
        h_shift /= w_sum

        # Protect extreme saturation & neutrals softly
        sat_rolloff = 1.0 - 0.45 * _smoothstep(0.16, 0.30, g_chroma)
        eff_gain = 1.0 + (c_gain - 1.0) * sat_rolloff
        rot_rad = np.radians(h_shift * _smoothstep(0.015, 0.06, g_chroma))
        cos_r = np.cos(rot_rad) * eff_gain
        sin_r = np.sin(rot_rad) * eff_gain

        # Split-tone (a, b) cast shift anchored away from pure black/white
        tone_w = _smoothstep(0.04, 0.25, gl) * (1.0 - _smoothstep(0.78, 0.98, gl))
        hi_mix = _smoothstep(0.30, 0.72, gl)
        aa = ga * cos_r - gb * sin_r + tone_w * (d_sh_a + (d_hi_a - d_sh_a) * hi_mix) * 0.85
        bb = gb * cos_r + ga * sin_r + tone_w * (d_sh_b + (d_hi_b - d_sh_b) * hi_mix) * 0.85

    graded = np.clip(_oklab_to_srgb_gamut_projected(target_l, aa, bb), 0.0, 1.0).astype(np.float32, copy=False)
    flat = np.ascontiguousarray(graded.reshape(-1, 3), dtype=np.float32)
    parsed = ParsedCubeLut(
        size=int(size),
        domain_min=np.zeros(3, dtype=np.float32),
        domain_max=np.ones(3, dtype=np.float32),
        table=graded,
        flat_table=flat,
        title=name.strip() or "Matched Look",
    )

    if data_dir is not None:
        cube_text = serialize_cube_lut(parsed, title=name)
        return save_custom_lut(data_dir, name, cube_text)

    slug = _SAFE_SLUG_RE.sub("_", (name or "matched_look").lower()).strip("_")[:48] or "matched_look"
    lut_id = f"custom_{slug}"
    with _LUT_CACHE_LOCK:
        if len(_EPHEMERAL_LUT_CACHE) >= 32:
            _EPHEMERAL_LUT_CACHE.clear()
        _EPHEMERAL_LUT_CACHE[lut_id] = parsed

    return LutInfoOut(
        id=lut_id,
        name=name.strip() or "Matched Look",
        description=f"Reference-matched {size}x{size}x{size} OKLab 3D LUT",
        category="custom",
        is_builtin=False,
        preview_swatches=_sample_preview_swatches(parsed),
    )
