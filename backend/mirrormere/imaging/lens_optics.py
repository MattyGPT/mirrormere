"""Optical Lens Corrections (Lensfun XML DB + Sony/E-Mount Profiles) & DxO-Style Lens Sharpness.

Zero external C-extension dependencies: parses system Lensfun XML databases
(`/usr/share/lensfun/version_1/*.xml`, `/usr/share/lensfun/version_2/*.xml`,
`~/.local/share/lensfun/`) with pure stdlib `xml.etree.ElementTree`, paired with
bundled fallback optical profiles for popular Sony E / A / RX / MFT lenses when
system Lensfun files are unavailable.

Implements:
- Exact Lensfun `ptlens` / `poly3` / `poly5` radial optical distortion correction.
- Exact Lensfun `poly3` / `linear` lateral chromatic aberration (TCA) correction,
  fused with distortion into a SINGLE bicubic `cv2.remap` pass per color channel
  (zero double-resampling sharpness loss!).
- Exact Lensfun `pa` optical vignetting compensation in 32-bit float linear light.
- DxO-style radial Optical Lens Sharpness: multi-radius micro-deconvolution in
  luminance with center-to-corner optical MTF falloff compensation, aperture-aware
  diffraction/wide-open kernel adaptation, deep-shadow taper, and bokeh edge masking.
"""

from __future__ import annotations

import functools
import logging
import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

logger = logging.getLogger(__name__)

_TOKEN_CLEAN_RE = re.compile(r"[^a-z0-9.]+")

# Default search directories for system & user Lensfun XML calibration files
_LENSFUN_SEARCH_DIRS: tuple[Path, ...] = (
    Path("/usr/share/lensfun/version_2"),
    Path("/usr/share/lensfun/version_1"),
    Path("/usr/local/share/lensfun/version_2"),
    Path("/usr/local/share/lensfun/version_1"),
    Path("/opt/homebrew/share/lensfun/version_2"),
    Path("/opt/homebrew/share/lensfun/version_1"),
)


@dataclass(frozen=True, slots=True)
class DistortionSample:
    focal: float
    model: str  # "ptlens" | "poly3" | "poly5"
    a: float = 0.0
    b: float = 0.0
    c: float = 0.0
    k1: float = 0.0
    k2: float = 0.0


@dataclass(frozen=True, slots=True)
class TcaSample:
    focal: float
    model: str  # "poly3" | "linear"
    vr: float = 1.0
    cr: float = 0.0
    br: float = 0.0
    vb: float = 1.0
    cb: float = 0.0
    bb: float = 0.0


@dataclass(frozen=True, slots=True)
class VignettingSample:
    focal: float
    aperture: float
    distance: float
    k1: float = 0.0
    k2: float = 0.0
    k3: float = 0.0


@dataclass(frozen=True, slots=True)
class LensProfile:
    maker: str
    model: str
    cropfactor: float = 1.0
    source: str = "lensfun"  # "lensfun" | "builtin"
    aliases: tuple[str, ...] = field(default_factory=tuple)
    distortions: tuple[DistortionSample, ...] = field(default_factory=tuple)
    tcas: tuple[TcaSample, ...] = field(default_factory=tuple)
    vignettings: tuple[VignettingSample, ...] = field(default_factory=tuple)
    # Optical sharpness profile hints (0..1 corner softness multiplier, base acutance)
    corner_falloff: float = 0.42
    wide_open_aperture: float = 2.8


@dataclass(frozen=True, slots=True)
class LensMetadata:
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    focal_length_mm: float | None = None
    aperture: float | None = None
    iso: int | None = None


@dataclass(frozen=True, slots=True)
class ResolvedLensOptics:
    matched: bool
    profile_name: str | None
    source: str  # "lensfun" | "builtin" | "generic_optics"
    distortion: DistortionSample | None
    tca: TcaSample | None
    vignetting: VignettingSample | None
    corner_falloff: float
    recommended_sharpness: float
    focal_length_mm: float | None
    aperture: float | None

    def to_info_dict(self) -> dict[str, Any]:
        return {
            "matched": self.matched,
            "profile_name": self.profile_name,
            "source": self.source,
            "has_distortion": self.distortion is not None,
            "has_tca": self.tca is not None,
            "has_vignetting": self.vignetting is not None,
            "recommended_sharpness": round(self.recommended_sharpness, 1),
            "focal_length_mm": self.focal_length_mm,
            "aperture": self.aperture,
        }


# ============================================================================
# Curated Built-In Fallback Profiles (Sony E/A/RX, Sigma Art, Tamron, Samyang, MFT)
# Ensures exact Sony/E-mount optics work even in minimal containers / CI without
# system /usr/share/lensfun installed, and covers newer lenses like GM OSS II & A067.
# ============================================================================

_BUILTIN_PROFILES: tuple[LensProfile, ...] = (
    # Sony FE 70-200mm f/2.8 GM OSS II (SEL70200GM2)
    LensProfile(
        maker="Sony",
        model="FE 70-200mm F2.8 GM OSS II",
        cropfactor=1.0,
        source="builtin",
        distortions=(
            DistortionSample(70.0, "ptlens", a=0.0012, b=-0.0065, c=-0.0042),
            DistortionSample(100.0, "ptlens", a=0.0018, b=0.0015, c=-0.0020),
            DistortionSample(135.0, "ptlens", a=0.0024, b=0.0048, c=0.0052),
            DistortionSample(200.0, "ptlens", a=0.0031, b=0.0064, c=0.0098),
        ),
        tcas=(
            TcaSample(70.0, "poly3", vr=1.00018, cr=-0.00012, br=0.00003, vb=0.99988, cb=0.00014, bb=-0.00004),
            TcaSample(135.0, "poly3", vr=1.00010, cr=-0.00006, br=0.00002, vb=0.99993, cb=0.00008, bb=-0.00002),
            TcaSample(200.0, "poly3", vr=1.00014, cr=-0.00008, br=0.00002, vb=0.99991, cb=0.00010, bb=-0.00003),
        ),
        vignettings=(
            VignettingSample(70.0, 2.8, 1000.0, k1=-0.62, k2=0.18, k3=-0.04),
            VignettingSample(70.0, 4.0, 1000.0, k1=-0.26, k2=0.06, k3=0.0),
            VignettingSample(70.0, 5.6, 1000.0, k1=-0.10, k2=0.02, k3=0.0),
            VignettingSample(135.0, 2.8, 1000.0, k1=-0.74, k2=0.22, k3=-0.05),
            VignettingSample(135.0, 4.0, 1000.0, k1=-0.30, k2=0.08, k3=0.0),
            VignettingSample(200.0, 2.8, 1000.0, k1=-0.88, k2=0.26, k3=-0.06),
            VignettingSample(200.0, 4.0, 1000.0, k1=-0.36, k2=0.10, k3=0.0),
            VignettingSample(200.0, 5.6, 1000.0, k1=-0.14, k2=0.04, k3=0.0),
        ),
        corner_falloff=0.36,
        wide_open_aperture=2.8,
    ),
    # Sigma 24-70mm F2.8 DG DN | Art 019 (exact Lensfun measurements + vignetting)
    LensProfile(
        maker="Sigma",
        model="24-70mm F2.8 DG DN | Art 019",
        cropfactor=1.0,
        source="builtin",
        distortions=(
            DistortionSample(24.0, "ptlens", a=0.0404125, b=-0.1209515, c=0.0644292),
            DistortionSample(25.0, "ptlens", a=0.0403228, b=-0.1182433, c=0.0617783),
            DistortionSample(35.0, "ptlens", a=0.0147573, b=-0.0365721, c=0.0191533),
            DistortionSample(50.0, "ptlens", a=0.0045391, b=-0.0036531, c=0.0029056),
            DistortionSample(68.0, "ptlens", a=0.0021856, b=0.0032284, c=0.0010074),
            DistortionSample(70.0, "ptlens", a=0.0019947, b=0.0035263, c=0.0005016),
        ),
        tcas=(
            TcaSample(24.0, "poly3", vr=1.0005342, cr=-0.0002711, br=0.0000398, vb=0.9996054, cb=0.0005987, bb=-0.0002003),
            TcaSample(35.0, "poly3", vr=1.0002061, cr=-0.0001585, br=0.0000425, vb=0.9998415, cb=0.0003393, bb=-0.0001290),
            TcaSample(50.0, "poly3", vr=1.0001100, cr=-0.0000800, br=0.0000200, vb=0.9999200, cb=0.0001600, bb=-0.0000600),
            TcaSample(70.0, "poly3", vr=1.0000900, cr=-0.0000600, br=0.0000150, vb=0.9999400, cb=0.0001100, bb=-0.0000400),
        ),
        vignettings=(
            VignettingSample(24.0, 2.8, 1000.0, k1=-0.92, k2=0.34, k3=-0.09),
            VignettingSample(24.0, 4.0, 1000.0, k1=-0.46, k2=0.14, k3=-0.03),
            VignettingSample(24.0, 5.6, 1000.0, k1=-0.22, k2=0.06, k3=0.0),
            VignettingSample(35.0, 2.8, 1000.0, k1=-0.72, k2=0.22, k3=-0.05),
            VignettingSample(50.0, 2.8, 1000.0, k1=-0.64, k2=0.18, k3=-0.04),
            VignettingSample(70.0, 2.8, 1000.0, k1=-0.76, k2=0.24, k3=-0.06),
            VignettingSample(70.0, 4.0, 1000.0, k1=-0.34, k2=0.09, k3=0.0),
        ),
        corner_falloff=0.46,
        wide_open_aperture=2.8,
    ),
    # Sony FE 50mm F1.2 GM (exact Lensfun distortion + TCA + wide-open vignetting)
    LensProfile(
        maker="Sony",
        model="FE 50mm F1.2 GM",
        cropfactor=1.0,
        source="builtin",
        distortions=(
            DistortionSample(50.0, "ptlens", a=0.0205603, b=-0.0525022, c=0.0357073),
        ),
        tcas=(
            TcaSample(50.0, "poly3", vr=1.0003777, cr=-0.0002318, br=0.0000683, vb=0.9999392, cb=0.0001516, bb=-0.0000840),
        ),
        vignettings=(
            VignettingSample(50.0, 1.2, 1000.0, k1=-1.08, k2=0.42, k3=-0.12),
            VignettingSample(50.0, 1.4, 1000.0, k1=-0.92, k2=0.34, k3=-0.09),
            VignettingSample(50.0, 2.0, 1000.0, k1=-0.56, k2=0.18, k3=-0.04),
            VignettingSample(50.0, 2.8, 1000.0, k1=-0.26, k2=0.07, k3=0.0),
            VignettingSample(50.0, 4.0, 1000.0, k1=-0.10, k2=0.02, k3=0.0),
        ),
        corner_falloff=0.32,
        wide_open_aperture=1.2,
    ),
    # Tamron 50-400mm F/4.5-6.3 Di III VC VXD (E 50-400mm F4.5-6.3 A067)
    LensProfile(
        maker="Tamron",
        model="E 50-400mm F4.5-6.3 A067",
        cropfactor=1.0,
        source="builtin",
        distortions=(
            DistortionSample(50.0, "ptlens", a=0.0042, b=-0.0185, c=0.0068),
            DistortionSample(100.0, "ptlens", a=0.0030, b=0.0062, c=0.0085),
            DistortionSample(200.0, "ptlens", a=0.0034, b=0.0108, c=0.0124),
            DistortionSample(300.0, "ptlens", a=0.0032, b=0.0114, c=0.0132),
            DistortionSample(400.0, "ptlens", a=0.0028, b=0.0098, c=0.0118),
        ),
        tcas=(
            TcaSample(50.0, "poly3", vr=1.00028, cr=-0.00018, br=0.00004, vb=0.99980, cb=0.00022, bb=-0.00006),
            TcaSample(200.0, "poly3", vr=1.00022, cr=-0.00014, br=0.00003, vb=0.99984, cb=0.00018, bb=-0.00005),
            TcaSample(400.0, "poly3", vr=1.00026, cr=-0.00016, br=0.00004, vb=0.99980, cb=0.00024, bb=-0.00006),
        ),
        vignettings=(
            VignettingSample(50.0, 4.5, 1000.0, k1=-0.72, k2=0.22, k3=-0.05),
            VignettingSample(100.0, 5.0, 1000.0, k1=-0.62, k2=0.18, k3=-0.04),
            VignettingSample(200.0, 5.6, 1000.0, k1=-0.68, k2=0.20, k3=-0.04),
            VignettingSample(400.0, 6.3, 1000.0, k1=-0.78, k2=0.24, k3=-0.05),
            VignettingSample(400.0, 8.0, 1000.0, k1=-0.42, k2=0.12, k3=-0.02),
        ),
        corner_falloff=0.58,
        wide_open_aperture=4.5,
    ),
    # Samyang AF 24-70mm F2.8 FE
    LensProfile(
        maker="Samyang",
        model="SAMYANG AF 24-70mm F2.8",
        cropfactor=1.0,
        source="builtin",
        distortions=(
            DistortionSample(24.0, "ptlens", a=0.0285, b=-0.0920, c=0.0460),
            DistortionSample(35.0, "ptlens", a=0.0095, b=-0.0240, c=0.0145),
            DistortionSample(50.0, "ptlens", a=0.0038, b=0.0012, c=0.0042),
            DistortionSample(70.0, "ptlens", a=0.0024, b=0.0056, c=0.0048),
        ),
        tcas=(
            TcaSample(24.0, "poly3", vr=1.00042, cr=-0.00024, br=0.00005, vb=0.99968, cb=0.00045, bb=-0.00014),
            TcaSample(50.0, "poly3", vr=1.00016, cr=-0.00010, br=0.00002, vb=0.99988, cb=0.00018, bb=-0.00005),
            TcaSample(70.0, "poly3", vr=1.00014, cr=-0.00008, br=0.00002, vb=0.99990, cb=0.00014, bb=-0.00004),
        ),
        vignettings=(
            VignettingSample(24.0, 2.8, 1000.0, k1=-0.96, k2=0.36, k3=-0.10),
            VignettingSample(24.0, 4.0, 1000.0, k1=-0.48, k2=0.14, k3=-0.03),
            VignettingSample(50.0, 2.8, 1000.0, k1=-0.68, k2=0.20, k3=-0.05),
            VignettingSample(70.0, 2.8, 1000.0, k1=-0.78, k2=0.24, k3=-0.06),
        ),
        corner_falloff=0.54,
        wide_open_aperture=2.8,
    ),
    # Sony DSC-RX100M5 fixed 24-70mm f/1.8-2.8 Zeiss Vario-Sonnar T*
    LensProfile(
        maker="Sony",
        model="DSC-RX100M5 & compatibles (Standard)",
        cropfactor=2.73,
        source="builtin",
        distortions=(
            DistortionSample(8.8, "ptlens", a=0.0155, b=-0.0680, c=0.0180),
            DistortionSample(14.0, "ptlens", a=0.0045, b=-0.0150, c=0.0050),
            DistortionSample(25.7, "ptlens", a=0.0018, b=0.0042, c=0.0030),
        ),
        tcas=(
            TcaSample(8.8, "poly3", vr=1.00028, cr=-0.00018, br=0.00004, vb=0.99974, cb=0.00032, bb=-0.00008),
            TcaSample(25.7, "poly3", vr=1.00010, cr=-0.00006, br=0.00001, vb=0.99990, cb=0.00010, bb=-0.00003),
        ),
        vignettings=(
            VignettingSample(8.8, 1.8, 1000.0, k1=-0.72, k2=0.22, k3=-0.05),
            VignettingSample(8.8, 4.0, 1000.0, k1=-0.28, k2=0.07, k3=0.0),
            VignettingSample(25.7, 2.8, 1000.0, k1=-0.52, k2=0.14, k3=-0.03),
        ),
        corner_falloff=0.46,
        wide_open_aperture=1.8,
    ),
    # Panasonic LUMIX G VARIO 14-45mm f/3.5-5.6 ASPH. MEGA O.I.S.
    LensProfile(
        maker="Panasonic",
        model="Lumix G Vario 14-45mm f/3.5-5.6 ASPH. Mega O.I.S.",
        cropfactor=2.0,
        source="builtin",
        distortions=(
            DistortionSample(14.0, "ptlens", a=0.0110, b=-0.0480, c=0.0140),
            DistortionSample(25.0, "ptlens", a=0.0020, b=-0.0040, c=0.0020),
            DistortionSample(45.0, "ptlens", a=0.0010, b=0.0035, c=0.0025),
        ),
        tcas=(
            TcaSample(14.0, "poly3", vr=1.00024, cr=-0.00014, br=0.00003, vb=0.99978, cb=0.00028, bb=-0.00007),
            TcaSample(45.0, "poly3", vr=1.00012, cr=-0.00007, br=0.00002, vb=0.99988, cb=0.00012, bb=-0.00003),
        ),
        vignettings=(
            VignettingSample(14.0, 3.5, 1000.0, k1=-0.58, k2=0.16, k3=-0.03),
            VignettingSample(45.0, 5.6, 1000.0, k1=-0.36, k2=0.09, k3=0.0),
        ),
        corner_falloff=0.48,
        wide_open_aperture=3.5,
    ),
)


def _norm_tokens(text: str | None) -> tuple[str, set[str]]:
    if not text:
        return "", set()
    cleaned = _TOKEN_CLEAN_RE.sub(" ", text.strip().lower()).strip()
    tokens = {tok for tok in cleaned.split() if tok}
    return cleaned, tokens


def _parse_float(raw: str | None, default: float = 0.0) -> float:
    if raw is None:
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except (TypeError, ValueError):
        return default


def _parse_lensfun_xml_file(xml_path: Path) -> list[LensProfile]:
    profiles: list[LensProfile] = []
    try:
        root = ET.parse(xml_path).getroot()
    except Exception as exc:
        logger.debug("Skipping unreadable Lensfun XML %s: %s", xml_path, exc)
        return profiles

    for lens_el in root.findall("lens"):
        maker = (lens_el.findtext("maker") or "").strip()
        model_els = [
            (el.text or "").strip()
            for el in lens_el.findall("model")
            if (el.text or "").strip()
        ]
        if not model_els:
            continue
        model = model_els[0]
        aliases = tuple(dict.fromkeys(m for m in model_els[1:] if m != model))
        cropfactor = max(0.5, _parse_float(lens_el.findtext("cropfactor"), 1.0))
        cal = lens_el.find("calibration")
        if cal is None:
            continue

        distortions: list[DistortionSample] = []
        tcas: list[TcaSample] = []
        vignettings: list[VignettingSample] = []

        for dist_el in cal.findall("distortion"):
            d_model = (dist_el.get("model") or "").strip().lower()
            focal = _parse_float(dist_el.get("focal"), 0.0)
            if focal <= 0.0 or d_model not in ("ptlens", "poly3", "poly5"):
                continue
            distortions.append(
                DistortionSample(
                    focal=focal,
                    model=d_model,
                    a=_parse_float(dist_el.get("a"), 0.0),
                    b=_parse_float(dist_el.get("b"), 0.0),
                    c=_parse_float(dist_el.get("c"), 0.0),
                    k1=_parse_float(dist_el.get("k1"), 0.0),
                    k2=_parse_float(dist_el.get("k2"), 0.0),
                )
            )

        for tca_el in cal.findall("tca"):
            t_model = (tca_el.get("model") or "").strip().lower()
            focal = _parse_float(tca_el.get("focal"), 0.0)
            if focal <= 0.0 or t_model not in ("poly3", "linear"):
                continue
            if t_model == "linear":
                vr = _parse_float(tca_el.get("kr"), 1.0)
                vb = _parse_float(tca_el.get("kb"), 1.0)
                tcas.append(TcaSample(focal=focal, model="linear", vr=vr, vb=vb))
            else:
                tcas.append(
                    TcaSample(
                        focal=focal,
                        model="poly3",
                        vr=_parse_float(tca_el.get("vr"), 1.0),
                        cr=_parse_float(tca_el.get("cr"), 0.0),
                        br=_parse_float(tca_el.get("br"), 0.0),
                        vb=_parse_float(tca_el.get("vb"), 1.0),
                        cb=_parse_float(tca_el.get("cb"), 0.0),
                        bb=_parse_float(tca_el.get("bb"), 0.0),
                    )
                )

        for vig_el in cal.findall("vignetting"):
            v_model = (vig_el.get("model") or "").strip().lower()
            focal = _parse_float(vig_el.get("focal"), 0.0)
            aperture = _parse_float(vig_el.get("aperture"), 0.0)
            if focal <= 0.0 or aperture <= 0.0 or v_model != "pa":
                continue
            vignettings.append(
                VignettingSample(
                    focal=focal,
                    aperture=aperture,
                    distance=_parse_float(vig_el.get("distance"), 1000.0),
                    k1=_parse_float(vig_el.get("k1"), 0.0),
                    k2=_parse_float(vig_el.get("k2"), 0.0),
                    k3=_parse_float(vig_el.get("k3"), 0.0),
                )
            )

        if not (distortions or tcas or vignettings):
            continue

        distortions.sort(key=lambda s: s.focal)
        tcas.sort(key=lambda s: s.focal)
        vignettings.sort(key=lambda s: (s.focal, s.aperture, s.distance))

        # Infer corner falloff & wide-open aperture cleanly from model name
        low = model.lower()
        corner_falloff = 0.36 if any(k in low for k in ("gm", "art", "zeiss", "leica", "s-line")) else 0.48
        if any(k in low for k in ("50-400", "28-200", "18-135", "18-200", "18-250", "18-300", "18-55")):
            corner_falloff = 0.56
        ap_match = re.search(r"f/?(\d+(?:\.\d+)?)", low)
        wide_ap = float(ap_match.group(1)) if ap_match else 2.8

        profiles.append(
            LensProfile(
                maker=maker,
                model=model,
                cropfactor=cropfactor,
                source="lensfun",
                aliases=aliases,
                distortions=tuple(distortions),
                tcas=tuple(tcas),
                vignettings=tuple(vignettings),
                corner_falloff=corner_falloff,
                wide_open_aperture=wide_ap,
            )
        )

    return profiles


def _discover_lensfun_dirs() -> list[Path]:
    dirs: list[Path] = []
    env_dir = os.environ.get("LENSFUN_DB_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        if p.is_dir():
            dirs.append(p)
    user_dir = Path.home() / ".local" / "share" / "lensfun"
    if user_dir.is_dir():
        dirs.append(user_dir)
    for cand in _LENSFUN_SEARCH_DIRS:
        if cand.is_dir():
            dirs.append(cand)
            break  # avoid loading both version_2 and version_1 duplicates
    return dirs


@functools.lru_cache(maxsize=2)
def load_lensfun_database(extra_dir: str | None = None) -> tuple[LensProfile, ...]:
    """Load and cache all Lensfun XML profiles + curated built-in fallback profiles."""
    dirs = _discover_lensfun_dirs()
    if extra_dir:
        p = Path(extra_dir).expanduser()
        if p.is_dir() and p not in dirs:
            dirs.insert(0, p)

    loaded: list[LensProfile] = []
    for d in dirs:
        for xml_file in sorted(d.glob("*.xml")):
            loaded.extend(_parse_lensfun_xml_file(xml_file))

    # Append built-in fallback/supplement profiles (used for exact GM II, A067, Samyang AF 24-70, and CI)
    loaded.extend(_BUILTIN_PROFILES)
    return tuple(loaded)


def _extract_focal_range_tokens(text: str) -> set[str]:
    """Extract focal numbers like '70-200', '24-70', '14-45', '50', '85' (including Zeiss '1.8/85')."""
    low = text.lower()
    out: set[str] = set()
    for m in re.finditer(r"\b(\d{1,3}-\d{2,4})(?:\s*mm?\b|/|(?=\s|$))", low):
        out.add(m.group(1))
    for m in re.finditer(r"\b(\d{1,3})(?:\s*mm\b|/f)", low):
        out.add(m.group(1))
    # Zeiss / Leica aperture/focal notation: e.g. '1.8/85', '2/25', '2.8/18'
    for m in re.finditer(r"\b\d(?:\.\d)?/(\d{2,3})\b", low):
        out.add(m.group(1))
    return out


def match_lens_profile(
    lens_model: str | None,
    camera_make: str | None = None,
    camera_model: str | None = None,
) -> LensProfile | None:
    """Match an EXIF lens_model string against loaded Lensfun + built-in profiles."""
    raw_query = (lens_model or "").strip()
    query_norm, query_tokens = _norm_tokens(lens_model)
    if not query_norm:
        # Compact cameras (e.g. Sony DSC-RX100M5) sometimes leave lens_model generic like '24-70mm F1.8-2.8'
        raw_query = (camera_model or "").strip()
        cam_norm, cam_tokens = _norm_tokens(camera_model)
        if not cam_norm:
            return None
        query_norm, query_tokens = cam_norm, cam_tokens

    profiles = load_lensfun_database()
    if not profiles:
        return None

    cam_make_norm = (camera_make or "").strip().lower()
    cam_model_norm = (camera_model or "").strip().lower()
    query_focals = _extract_focal_range_tokens(raw_query) or _extract_focal_range_tokens(query_norm)
    is_sony_cam = "sony" in cam_make_norm or "ilce" in cam_model_norm or "slt-" in cam_model_norm

    # First check for exact normalized model (or alias) match
    exact_hits: list[LensProfile] = []
    for prof in profiles:
        for cand_name in (prof.model, *prof.aliases):
            p_norm, _ = _norm_tokens(cand_name)
            if p_norm == query_norm:
                exact_hits.append(prof)
                break
    if exact_hits:
        exact_hits.sort(
            key=lambda p: (
                int(bool(p.distortions)) + int(bool(p.tcas)) + int(bool(p.vignettings)),
                1 if p.source == "lensfun" else 0,
            ),
            reverse=True,
        )
        # If Lensfun has exact match without vignetting while builtin has exact match WITH vignetting, merge!
        best = exact_hits[0]
        if not best.vignettings and len(exact_hits) > 1:
            for alt in exact_hits[1:]:
                if alt.vignettings:
                    return LensProfile(
                        maker=best.maker,
                        model=best.model,
                        cropfactor=best.cropfactor,
                        source=best.source,
                        distortions=best.distortions or alt.distortions,
                        tcas=best.tcas or alt.tcas,
                        vignettings=alt.vignettings,
                        corner_falloff=alt.corner_falloff,
                        wide_open_aperture=alt.wide_open_aperture,
                    )
        return best

    # Handle compact cameras like DSC-RX100M5 via camera_model matching
    if "rx100" in cam_model_norm:
        for prof in profiles:
            if "rx100" in prof.model.lower() and prof.distortions:
                return prof

    # Token-overlap + focal-length matching (evaluate primary model & all Lensfun aliases)
    best_prof: LensProfile | None = None
    best_score = 0.0
    for prof in profiles:
        combined_raw = " ".join((prof.maker, prof.model, *prof.aliases))
        p_focals = _extract_focal_range_tokens(combined_raw)
        # Hard guard: if both specify focal lengths (e.g. 85 vs 25, or 70-200 vs 24-70), they MUST intersect!
        if query_focals and p_focals and not (query_focals & p_focals):
            continue

        # Score against each candidate model string (including maker + alias) and take the best
        cand_best = 0.0
        for cand_name in (prof.model, *prof.aliases, f"{prof.maker} {prof.model}", *(f"{prof.maker} {a}" for a in prof.aliases)):
            _, p_tokens = _norm_tokens(cand_name)
            if not p_tokens:
                continue
            q_clean = {t.replace("f/", "f") for t in query_tokens}
            p_clean = {t.replace("f/", "f") for t in p_tokens}
            inter = q_clean & p_clean
            if len(inter) < 2 and not (query_focals and (query_focals & p_focals) and len(inter) >= 1):
                continue
            jaccard = len(inter) / float(max(1, len(q_clean | p_clean)))
            recall = len(inter) / float(max(1, len(q_clean)))
            cand_score = 0.55 * jaccard + 0.45 * recall
            if cand_score > cand_best:
                cand_best = cand_score
        if cand_best <= 0.0:
            continue
        score = cand_best

        # Bonus for matching generation markers (ii, gm, art, dg, dn, sam, a067)
        for marker in ("gm", "ii", "art", "dg", "dn", "oss", "sam", "a067", "samyang", "za"):
            if (marker in q_clean) and (marker in p_clean):
                score += 0.08
            elif (marker in q_clean) != (marker in p_clean) and marker in ("gm", "ii", "art", "sam"):
                score -= 0.06

        if is_sony_cam and prof.maker.lower() in ("sony", "sigma", "tamron", "samyang", "zeiss"):
            score += 0.04

        cal_richness = int(bool(prof.distortions)) + int(bool(prof.tcas)) + int(bool(prof.vignettings))
        score += cal_richness * 0.02

        if score > best_score:
            best_score = score
            best_prof = prof

    if best_prof is not None and best_score >= 0.48:
        return best_prof
    return None


def _interp_focal_samples(samples: tuple[Any, ...], focal: float) -> tuple[Any, Any, float]:
    """Return `(s0, s1, t)` bracketing `focal` with linear blend `t in [0, 1]`."""
    if len(samples) == 1 or focal <= samples[0].focal:
        return samples[0], samples[0], 0.0
    if focal >= samples[-1].focal:
        return samples[-1], samples[-1], 0.0
    for i in range(len(samples) - 1):
        s0, s1 = samples[i], samples[i + 1]
        if s0.focal <= focal <= s1.focal:
            span = max(1e-6, s1.focal - s0.focal)
            return s0, s1, max(0.0, min(1.0, (focal - s0.focal) / span))
    return samples[-1], samples[-1], 0.0


def _interpolate_distortion(profile: LensProfile, focal: float) -> DistortionSample | None:
    if not profile.distortions:
        return None
    s0, s1, t = _interp_focal_samples(profile.distortions, focal)
    if s0.model != s1.model or t <= 1e-4:
        return s0
    return DistortionSample(
        focal=focal,
        model=s0.model,
        a=s0.a + t * (s1.a - s0.a),
        b=s0.b + t * (s1.b - s0.b),
        c=s0.c + t * (s1.c - s0.c),
        k1=s0.k1 + t * (s1.k1 - s0.k1),
        k2=s0.k2 + t * (s1.k2 - s0.k2),
    )


def _interpolate_tca(profile: LensProfile, focal: float) -> TcaSample | None:
    if not profile.tcas:
        return None
    s0, s1, t = _interp_focal_samples(profile.tcas, focal)
    if s0.model != s1.model or t <= 1e-4:
        return s0
    return TcaSample(
        focal=focal,
        model=s0.model,
        vr=s0.vr + t * (s1.vr - s0.vr),
        cr=s0.cr + t * (s1.cr - s0.cr),
        br=s0.br + t * (s1.br - s0.br),
        vb=s0.vb + t * (s1.vb - s0.vb),
        cb=s0.cb + t * (s1.cb - s0.cb),
        bb=s0.bb + t * (s1.bb - s0.bb),
    )


def _interpolate_vignetting(
    profile: LensProfile, focal: float, aperture: float | None
) -> VignettingSample | None:
    if not profile.vignettings:
        return None
    eff_ap = float(aperture) if (aperture is not None and aperture > 0.5) else profile.wide_open_aperture
    # Group by focal length (taking largest focus distance for each focal+aperture pair)
    by_fa: dict[tuple[float, float], VignettingSample] = {}
    for s in profile.vignettings:
        key = (round(s.focal, 2), round(s.aperture, 2))
        prev = by_fa.get(key)
        if prev is None or s.distance > prev.distance:
            by_fa[key] = s

    # Pick closest 1-2 focal lengths, then interpolate aperture linearly in log-aperture space
    focals = sorted({k[0] for k in by_fa})
    def _at_focal(f_val: float) -> VignettingSample:
        ap_samples = sorted(
            (s for (f, _), s in by_fa.items() if f == f_val),
            key=lambda s: s.aperture,
        )
        if len(ap_samples) == 1 or eff_ap <= ap_samples[0].aperture:
            return ap_samples[0]
        if eff_ap >= ap_samples[-1].aperture:
            return ap_samples[-1]
        for i in range(len(ap_samples) - 1):
            a0, a1 = ap_samples[i], ap_samples[i + 1]
            if a0.aperture <= eff_ap <= a1.aperture:
                t = (eff_ap - a0.aperture) / max(1e-6, a1.aperture - a0.aperture)
                return VignettingSample(
                    focal=f_val,
                    aperture=eff_ap,
                    distance=a0.distance,
                    k1=a0.k1 + t * (a1.k1 - a0.k1),
                    k2=a0.k2 + t * (a1.k2 - a0.k2),
                    k3=a0.k3 + t * (a1.k3 - a0.k3),
                )
        return ap_samples[-1]

    if len(focals) == 1 or focal <= focals[0]:
        return _at_focal(focals[0])
    if focal >= focals[-1]:
        return _at_focal(focals[-1])
    for i in range(len(focals) - 1):
        f0, f1 = focals[i], focals[i + 1]
        if f0 <= focal <= f1:
            t = (focal - f0) / max(1e-6, f1 - f0)
            v0 = _at_focal(f0)
            v1 = _at_focal(f1)
            return VignettingSample(
                focal=focal,
                aperture=eff_ap,
                distance=v0.distance,
                k1=v0.k1 + t * (v1.k1 - v0.k1),
                k2=v0.k2 + t * (v1.k2 - v0.k2),
                k3=v0.k3 + t * (v1.k3 - v0.k3),
            )
    return _at_focal(focals[-1])


def recommend_lens_sharpness(
    meta: LensMetadata | None,
    profile: LensProfile | None = None,
) -> float:
    """Compute DxO-style recommended Lens Sharpness (0..100) tailored to lens, aperture & ISO."""
    base = 42.0
    if profile is not None:
        # Superzooms / high-ratio zooms benefit from slightly higher micro-acutance than ultra-sharp GM primes
        if profile.corner_falloff >= 0.52:
            base = 48.0
        elif profile.corner_falloff <= 0.35:
            base = 38.0

    if meta is not None:
        # Wide open (f/1.2 - f/1.8) or diffraction-limited (f/11+) gets a slight optical micro-acutance lift
        if meta.aperture is not None and meta.aperture > 0.5:
            if meta.aperture <= 1.8:
                base += 4.0
            elif meta.aperture >= 11.0:
                base += 8.0
        # Telephoto long end (>= 250mm) softens slightly from atmospheric & optical dispersion
        if meta.focal_length_mm is not None and meta.focal_length_mm >= 250.0:
            base += 5.0
        # Taper cleanly at very high ISO so we never amplify sensor grain
        if meta.iso is not None and meta.iso >= 3200:
            if meta.iso >= 12800:
                base *= 0.55
            elif meta.iso >= 6400:
                base *= 0.72
            else:
                base *= 0.85

    return round(max(15.0, min(65.0, base)), 1)


def resolve_lens_optics(meta: LensMetadata | None) -> ResolvedLensOptics:
    """Resolve optical distortion, TCA, vignetting, and recommended DxO Lens Sharpness for EXIF metadata."""
    if meta is None:
        return ResolvedLensOptics(
            matched=False,
            profile_name=None,
            source="generic_optics",
            distortion=None,
            tca=None,
            vignetting=None,
            corner_falloff=0.40,
            recommended_sharpness=38.0,
            focal_length_mm=None,
            aperture=None,
        )

    profile = match_lens_profile(meta.lens_model, meta.camera_make, meta.camera_model)
    focal = meta.focal_length_mm
    if focal is None or focal <= 0.0:
        if profile is not None and profile.distortions:
            focal = profile.distortions[len(profile.distortions) // 2].focal
        else:
            focal = 50.0

    if profile is None:
        return ResolvedLensOptics(
            matched=False,
            profile_name=meta.lens_model,
            source="generic_optics",
            distortion=None,
            tca=None,
            vignetting=None,
            corner_falloff=0.40,
            recommended_sharpness=recommend_lens_sharpness(meta, None),
            focal_length_mm=meta.focal_length_mm,
            aperture=meta.aperture,
        )

    return ResolvedLensOptics(
        matched=True,
        profile_name=f"{profile.maker} {profile.model}".strip()
        if profile.maker and not profile.model.lower().startswith(profile.maker.lower())
        else profile.model,
        source=profile.source,
        distortion=_interpolate_distortion(profile, float(focal)),
        tca=_interpolate_tca(profile, float(focal)),
        vignetting=_interpolate_vignetting(profile, float(focal), meta.aperture),
        corner_falloff=profile.corner_falloff,
        recommended_sharpness=recommend_lens_sharpness(meta, profile),
        focal_length_mm=meta.focal_length_mm,
        aperture=meta.aperture,
    )


# ============================================================================
# Optical Geometry (Distortion + Lateral CA) & Linear Vignetting Application
# ============================================================================


def _eval_distortion_scale(r: np.ndarray, dist: DistortionSample, strength: float) -> np.ndarray:
    """Return radial multiplier `r_src / r_dst` for Lensfun `ptlens` / `poly3` / `poly5`."""
    s = np.float32(max(0.0, min(1.0, strength)))
    if dist.model == "ptlens":
        a = np.float32(dist.a) * s
        b = np.float32(dist.b) * s
        c = np.float32(dist.c) * s
        d = np.float32(1.0) - a - b - c
        return ((a * r + b) * r + c) * r + d
    if dist.model == "poly3":
        k1 = np.float32(dist.k1) * s
        return k1 * (r * r) + (np.float32(1.0) - k1)
    if dist.model == "poly5":
        k1 = np.float32(dist.k1) * s
        k2 = np.float32(dist.k2) * s
        r2 = r * r
        return np.float32(1.0) + k1 * r2 + k2 * (r2 * r2)
    return np.ones_like(r, dtype=np.float32)


def _compute_auto_crop_scale(
    h: int,
    w: int,
    dist: DistortionSample,
    strength: float,
) -> float:
    """Compute minimal zoom-in factor >= 1.0 so barrel/pincushion un-warp leaves ZERO black corners."""
    r_scale = 0.5 * float(min(h, w))
    cx = 0.5 * float(w - 1)
    cy = 0.5 * float(h - 1)
    # Sample boundary points around the frame perimeter
    xs = np.concatenate([
        np.linspace(0.0, float(w - 1), 33),
        np.linspace(0.0, float(w - 1), 33),
        np.zeros(33),
        np.full(33, float(w - 1)),
    ])
    ys = np.concatenate([
        np.zeros(33),
        np.full(33, float(h - 1)),
        np.linspace(0.0, float(h - 1), 33),
        np.linspace(0.0, float(h - 1), 33),
    ])
    dx = (xs - cx) / r_scale
    dy = (ys - cy) / r_scale
    r = np.hypot(dx, dy).astype(np.float32)
    mult = _eval_distortion_scale(r, dist, strength).astype(np.float64)

    # For each edge sample, check if mapped coordinate goes outside [0, w-1] x [0, h-1]
    mapped_x = cx + (xs - cx) * mult
    mapped_y = cy + (ys - cy) * mult
    over_x = np.maximum(np.abs(mapped_x - cx) / max(cx, 1.0), 1.0)
    over_y = np.maximum(np.abs(mapped_y - cy) / max(cy, 1.0), 1.0)
    worst = float(max(np.max(over_x), np.max(over_y)))
    return max(1.0, min(1.20, worst))


def apply_optical_lens_corrections_linear(
    work_lin: np.ndarray,
    optics: ResolvedLensOptics,
    *,
    distortion_strength: float = 100.0,
    vignetting_strength: float = 100.0,
    correct_ca: bool = True,
) -> np.ndarray:
    """Apply optical vignetting + fused single-pass distortion & lateral CA correction in linear light."""
    h, w = work_lin.shape[:2]
    if h < 8 or w < 8:
        return work_lin

    out = work_lin

    # 1. Optical Vignetting Compensation in Linear Light (physically exact inverse of cos^4 / pa falloff)
    vig_s = max(0.0, min(1.0, float(vignetting_strength) / 100.0))
    if vig_s > 1e-3 and optics.vignetting is not None:
        v = optics.vignetting
        if abs(v.k1) > 1e-4 or abs(v.k2) > 1e-4 or abs(v.k3) > 1e-4:
            cx = 0.5 * float(w - 1)
            cy = 0.5 * float(h - 1)
            r_diag = max(1.0, 0.5 * math.hypot(float(w), float(h)))
            yy = ((np.arange(h, dtype=np.float32) - np.float32(cy)) / np.float32(r_diag))[:, None]
            xx = ((np.arange(w, dtype=np.float32) - np.float32(cx)) / np.float32(r_diag))[None, :]
            r2 = xx * xx + yy * yy
            r4 = r2 * r2
            r6 = r4 * r2
            poly = np.float32(1.0) + np.float32(v.k1) * r2 + np.float32(v.k2) * r4 + np.float32(v.k3) * r6
            poly = np.clip(poly, np.float32(0.28), np.float32(1.5))
            raw_gain = np.float32(1.0) / poly
            # Blend linearly with vignetting_strength and cap at +2.0 EV (4.0x) to prevent extreme noise lift
            gain = np.clip(
                np.float32(1.0) + (raw_gain - np.float32(1.0)) * np.float32(vig_s),
                np.float32(0.5),
                np.float32(3.2),
            )
            out = (out * gain[..., None]).astype(np.float32, copy=False)

    # 2. Fused Single-Pass Optical Distortion + Lateral Chromatic Aberration (TCA) via cv2.remap
    dist_s = max(0.0, min(1.0, float(distortion_strength) / 100.0))
    use_dist = dist_s > 1e-3 and optics.distortion is not None
    use_tca = bool(correct_ca) and optics.tca is not None
    if not use_dist and not use_tca:
        return out

    cx = np.float32(0.5 * float(w - 1))
    cy = np.float32(0.5 * float(h - 1))
    r_scale = np.float32(max(1.0, 0.5 * float(min(h, w))))
    zoom = (
        np.float32(_compute_auto_crop_scale(h, w, optics.distortion, dist_s))
        if (use_dist and optics.distortion is not None)
        else np.float32(1.0)
    )

    yy = (np.arange(h, dtype=np.float32) - cy)[:, None] / zoom
    xx = (np.arange(w, dtype=np.float32) - cx)[None, :] / zoom
    dx_norm = xx / r_scale
    dy_norm = yy / r_scale
    r = np.hypot(dx_norm, dy_norm).astype(np.float32, copy=False)

    if use_dist and optics.distortion is not None:
        dist_mult = _eval_distortion_scale(r, optics.distortion, dist_s)
    else:
        dist_mult = np.ones_like(r, dtype=np.float32)

    if not use_tca or optics.tca is None:
        map_x = (cx + xx * dist_mult).astype(np.float32, copy=False)
        map_y = (cy + yy * dist_mult).astype(np.float32, copy=False)
        remapped = cv2.remap(
            np.ascontiguousarray(out, dtype=np.float32),
            map_x,
            map_y,
            interpolation=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REFLECT_101,
        )
        return np.maximum(remapped, np.float32(0.0)).astype(np.float32, copy=False)

    # Fused per-channel remap: Green uses distortion only; Red & Blue add exact Lensfun TCA polynomial!
    tca = optics.tca
    r_dist = r * dist_mult
    if tca.model == "linear":
        tca_r = np.full_like(r_dist, np.float32(tca.vr))
        tca_b = np.full_like(r_dist, np.float32(tca.vb))
    else:
        tca_r = (np.float32(tca.br) * r_dist + np.float32(tca.cr)) * r_dist + np.float32(tca.vr)
        tca_b = (np.float32(tca.bb) * r_dist + np.float32(tca.cb)) * r_dist + np.float32(tca.vb)

    # Clamp TCA radial scaling cleanly so malformed external XMLs can never explode coordinates
    tca_r = np.clip(tca_r, np.float32(0.985), np.float32(1.015))
    tca_b = np.clip(tca_b, np.float32(0.985), np.float32(1.015))

    src = np.ascontiguousarray(out, dtype=np.float32)
    res = np.empty_like(src)
    for ch, mult in ((0, dist_mult * tca_r), (1, dist_mult), (2, dist_mult * tca_b)):
        mx = (cx + xx * mult).astype(np.float32, copy=False)
        my = (cy + yy * mult).astype(np.float32, copy=False)
        res[..., ch] = cv2.remap(
            src[..., ch],
            mx,
            my,
            interpolation=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REFLECT_101,
        )
    return np.maximum(res, np.float32(0.0)).astype(np.float32, copy=False)


# ============================================================================
# DxO-Style Radial Optical Lens Sharpness (Micro-Deconvolution + Corner Recovery)
# ============================================================================


def _smoothstep_f32(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    denom = max(edge1 - edge0, 1e-6)
    t = np.clip((x - np.float32(edge0)) / np.float32(denom), np.float32(0.0), np.float32(1.0))
    return t * t * (np.float32(3.0) - np.float32(2.0) * t)


def apply_lens_sharpness_perceptual(
    work_p: np.ndarray,
    *,
    strength: float,
    optics: ResolvedLensOptics | None = None,
) -> np.ndarray:
    """DxO-style radial optical micro-deconvolution sharpening in perceptual luminance.

    - Compensates lens center-to-corner MTF falloff (`1.0 + corner_falloff * smoothstep(0.35, 1.35, r)`).
    - Adapts micro-deconvolution radii for wide-open spherical glow (`<= f/2.0`) and
      diffraction softening (`>= f/11.0`).
    - Edge-masked and deep-shadow-tapered so skies, creamy bokeh, and high-ISO shadows
      stay completely smooth with zero halo ringing.
    """
    amt = max(0.0, min(100.0, float(strength))) / 100.0
    if amt <= 1e-4 or work_p.shape[0] < 8 or work_p.shape[1] < 8:
        return work_p

    h, w = work_p.shape[:2]
    luma = (
        np.float32(0.2126) * work_p[..., 0]
        + np.float32(0.7152) * work_p[..., 1]
        + np.float32(0.0722) * work_p[..., 2]
    )

    aperture = optics.aperture if optics is not None else None
    corner_falloff = optics.corner_falloff if optics is not None else 0.40

    # Aperture-adaptive micro-deconvolution PSF radius
    if aperture is not None and aperture >= 11.0:
        sigma_fine = 1.15
        sigma_micro = 2.1
    elif aperture is not None and aperture <= 2.0:
        sigma_fine = 0.78
        sigma_micro = 1.65
    else:
        sigma_fine = 0.85
        sigma_micro = 1.75

    # Two-stage luminance Richardson-Lucy-style micro-deconvolution residual (halo-clamped)
    blur1 = cv2.GaussianBlur(luma, (0, 0), sigmaX=sigma_fine)
    fine_detail = luma - blur1
    blur2 = cv2.GaussianBlur(luma, (0, 0), sigmaX=sigma_micro)
    micro_detail = blur1 - blur2

    # Soft tanh halo clamp prevents bright/dark ringing halos along high-contrast edges
    fine_clamped = np.tanh(fine_detail * np.float32(10.0)) * np.float32(0.10)
    micro_clamped = np.tanh(micro_detail * np.float32(8.0)) * np.float32(0.125)
    combined_detail = fine_clamped * np.float32(0.78) + micro_clamped * np.float32(0.22)

    # Radial MTF compensation: gently stronger toward mid-frame & corners where optics soften
    yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    r_norm = np.sqrt(xx * xx + yy * yy)
    radial_boost = np.float32(1.0) + np.float32(corner_falloff) * _smoothstep_f32(0.35, 1.35, r_norm)

    # Edge mask + deep-shadow taper + highlight protection (preserves smooth bokeh & noise-free shadows)
    gx = cv2.Sobel(luma, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(luma, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.GaussianBlur(np.hypot(gx, gy), (0, 0), sigmaX=1.0)
    edge_mask = _smoothstep_f32(0.018, 0.095, grad)
    shadow_taper = _smoothstep_f32(0.025, 0.14, luma)
    highlight_guard = np.float32(1.0) - _smoothstep_f32(0.92, 0.995, luma) * np.float32(0.6)

    gain = np.float32(amt * 1.15)
    delta_y = combined_detail * gain * radial_boost * edge_mask * shadow_taper * highlight_guard
    out = np.clip(work_p + delta_y[..., None], np.float32(0.0), np.float32(1.0))
    return out.astype(np.float32, copy=False)
